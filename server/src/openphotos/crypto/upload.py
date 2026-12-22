"""Resumable uploads: one OPHE object written as independently encrypted parts (design 7.1).

This is the deliberate API extension that PR #15 (OP-018, departure 5) left open. Everything
else in this package encrypts an object in one pass under a DEK that is generated and dropped
inside the same call. A resumable upload cannot work like that: the parts of one object arrive
in separate requests, possibly days apart and on different processes, and a part may be sent
more than once. So the DEK has to outlive a request, and the same chunk may be encrypted twice.

The rules:

* **The DEK exists only wrapped.** ``new_upload_header`` generates it (through
  ``ophe.new_header``, the only place a DEK is ever generated) and returns the 108-byte header
  that holds it wrapped under the library key. The caller stores the header, never a DEK.
  ``PartSealer`` unwraps it again from that header for each request. No function here takes a
  DEK or a nonce.
* **Chunks belong to parts.** The part size is a multiple of the chunk size, so part ``p``
  (1-based) covers chunks ``(p-1)·k`` to ``p·k - 1`` with ``k = part_size / chunk_size``, and
  only the object's last chunk carries the final flag. Every part encrypts on its own; part 1
  also carries the header. The concatenation of the parts is exactly the object that
  ``ObjectEncryptor`` would have written with the same DEK.
* **The bucket's parts are cut from that ciphertext.** Cloudflare R2 only assembles parts that all
  have one size (the last may be smaller), and the header makes part 1 longer than the others. So
  an upload of three or more parts (``equal_parts``) is cut every ``bucket_part_size`` bytes: the
  108 bytes that stick out of part ``p`` (its *carry*) start bucket part ``p + 1``, and what sticks
  out of the last one is a bucket part of its own. Only finished ciphertext moves; the object is
  the same byte for byte, and nothing is encrypted for it.
* **Write-ahead part hash.** A part is encrypted only through a ``PartCommitment``, and the only
  way to get one is ``PartSealer.commit``. It hashes the plaintext itself (SHA-256 over the exact
  bytes that will be encrypted, held as immutable ``bytes``), asks the caller's ``PartLedger``
  to record ``(sha256, size)`` for the part durably **before** anything is encrypted, and gets
  back what the ledger holds. If the ledger already held something else, ``PartMismatch`` is
  raised and nothing is encrypted. ``seal`` encrypts the committed bytes once.

**Nonce-reuse argument.** Chunk nonces are ``(index, final)`` under a payload key derived from the
DEK and the fixed header (object id included), so a nonce can repeat only for the same upload
session (same header) and the same chunk index. Chunk ``i`` lies in exactly one part, and the
plan (plaintext length, part size) is fixed for the session, so ``(index, final)`` and the part
that covers it never change. The part's plaintext can only be encrypted after its SHA-256 and
length equalled the ledger's record for that part. The ledger is first-writer-wins, so every
encryption of chunk ``i`` ever performed under this key encrypted the same bytes (barring a
SHA-256 collision) and produced the same ciphertext: the provider learns nothing from a resend.
Different bytes for a part never reach the cipher. A new session means a new object id and a
new DEK, hence a new payload key.

**What the caller must guarantee** (and the server's ``upload_parts`` table does):

1. ``PartLedger.record_once`` is first-writer-wins per ``(session, part)`` across every process,
   and its record is durable (committed) before it returns.
2. The plaintext length and part size of a session never change (they define the chunk grid).
3. A record is never deleted or changed while the session's header can still be used.
"""

import hashlib
import uuid
from dataclasses import dataclass
from typing import Protocol

from openphotos.crypto import _primitives as p
from openphotos.crypto.errors import CryptoError
from openphotos.crypto.keks import Kek
from openphotos.crypto.ophe import (
    DEFAULT_LOG2_CHUNK,
    HEADER_LEN,
    MAX_LOG2_CHUNK,
    MAX_PLAINTEXT,
    MIN_LOG2_CHUNK,
    Expect,
    Role,
    chunk_count,
    ciphertext_length,
    new_header,
    open_header,
)

MAX_PARTS = 10_000  # S3's part limit (design 7.1, verify item V6)
DEFAULT_PART_SIZE = 8 * 1024 * 1024  # 128 chunks of 64 KiB


class PartMismatch(CryptoError):  # noqa: N818 - matches the API code part_mismatch
    """A part was sent again with bytes that differ from the ones recorded for it first.

    Nothing was encrypted. The session must not be used again (design 7.1 item 4).
    """

    def __init__(self, part_number: int) -> None:
        super().__init__(f"part {part_number} differs from the bytes recorded for it")
        self.part_number = part_number


class PartSizeError(ValueError):
    """The part number is outside the plan, or the part has the wrong length."""


@dataclass(frozen=True, slots=True)
class PartPlan:
    """The fixed layout of one upload: plaintext length, part size and chunk size."""

    plaintext_bytes: int
    part_size: int
    log2_chunk: int = DEFAULT_LOG2_CHUNK
    #: Cut the bucket's parts to one size. False: bucket part ``p`` is part ``p`` as it is, which
    #: R2 accepts for one or two parts only.
    equal_parts: bool = False

    def __post_init__(self) -> None:
        if not MIN_LOG2_CHUNK <= self.log2_chunk <= MAX_LOG2_CHUNK:
            raise ValueError("chunk size out of range")
        if not 0 <= self.plaintext_bytes <= MAX_PLAINTEXT:
            raise ValueError("plaintext length out of range")
        if self.part_size <= 0 or self.part_size % self.chunk_size:
            raise ValueError("the part size must be a positive multiple of the chunk size")
        if self.bucket_part_count > MAX_PARTS:
            raise ValueError(f"an upload has at most {MAX_PARTS} parts")

    @property
    def chunk_size(self) -> int:
        return 1 << self.log2_chunk

    @property
    def chunks_per_part(self) -> int:
        return self.part_size // self.chunk_size

    @property
    def part_count(self) -> int:
        """``max(1, ⌈L / P⌉)``: an empty object is one empty part (one final, empty chunk)."""
        return max(1, -(-self.plaintext_bytes // self.part_size))

    @property
    def chunk_count(self) -> int:
        return chunk_count(self.plaintext_bytes, self.chunk_size)

    @property
    def ciphertext_bytes(self) -> int:
        """Length of the assembled object: ``108 + L + 16·n``."""
        return ciphertext_length(self.plaintext_bytes, self.chunk_size)

    def check_part(self, part_number: int) -> None:
        if not 1 <= part_number <= self.part_count:
            raise PartSizeError(f"part number must be between 1 and {self.part_count}")

    def part_offset(self, part_number: int) -> int:
        """Plaintext offset of the part's first byte."""
        self.check_part(part_number)
        return (part_number - 1) * self.part_size

    def part_length(self, part_number: int) -> int:
        """Plaintext bytes in the part: ``part_size`` except for the last part."""
        start = self.part_offset(part_number)
        return min(self.part_size, self.plaintext_bytes - start)

    def chunk_range(self, part_number: int) -> range:
        """Chunk indexes covered by the part."""
        first = (part_number - 1) * self.chunks_per_part
        last = min(first + self.chunks_per_part, self.chunk_count)
        self.check_part(part_number)
        return range(first, last)

    def ciphertext_part_length(self, part_number: int) -> int:
        """Bytes the part contributes to the object (part 1 includes the header)."""
        chunks = len(self.chunk_range(part_number))
        header = HEADER_LEN if part_number == 1 else 0
        return header + self.part_length(part_number) + p.TAG_LEN * chunks

    # -- The bucket's parts ------------------------------------------------------------------

    @property
    def bucket_part_size(self) -> int:
        """Ciphertext bytes of a full part, without the header: the size of the equal parts."""
        return self.part_size + p.TAG_LEN * self.chunks_per_part

    @property
    def bucket_part_count(self) -> int:
        """Parts in the bucket: ``part_count``, or one more when the last one sticks out."""
        if not self.equal_parts:
            return self.part_count
        return -(-self.ciphertext_bytes // self.bucket_part_size)

    def carry_length(self, part_number: int) -> int:
        """Bytes at the end of the part's ciphertext that belong to the next bucket part."""
        self.check_part(part_number)
        if not self.equal_parts:
            return 0
        cut = part_number * self.bucket_part_size
        return max(0, min(HEADER_LEN + cut, self.ciphertext_bytes) - cut)

    def bucket_part_length(self, part_number: int) -> int:
        """Bytes in the bucket part that is sent with part ``part_number``."""
        before = self.carry_length(part_number - 1) if part_number > 1 else 0
        own = self.ciphertext_part_length(part_number) - self.carry_length(part_number)
        return before + own

    def carry(self, part_number: int, ciphertext: bytes) -> bytes:
        """The end of the part's ciphertext that the next bucket part starts with. It does not
        depend on any other part, so it is known as soon as this one is encrypted."""
        return ciphertext[len(ciphertext) - self.carry_length(part_number) :]

    def bucket_part(self, part_number: int, previous: bytes, ciphertext: bytes) -> bytes:
        """The bucket part for a part: the carry of the part before it, then its own ciphertext
        without its carry."""
        before = self.carry_length(part_number - 1) if part_number > 1 else 0
        if len(previous) != before or len(ciphertext) != self.ciphertext_part_length(part_number):
            raise ValueError("the pieces of this bucket part have the wrong length")
        if not self.equal_parts:
            return ciphertext
        end = len(ciphertext) - self.carry_length(part_number)
        return b"".join((previous, memoryview(ciphertext)[:end]))


def choose_part_size(
    plaintext_bytes: int,
    preferred: int = DEFAULT_PART_SIZE,
    *,
    log2_chunk: int = DEFAULT_LOG2_CHUNK,
) -> int:
    """``preferred`` (a multiple of the chunk size), raised for very large files so that the
    upload needs at most ``MAX_PARTS`` parts (design 7.1 item 2), counting the one that the
    equal cut may add at the end."""
    chunk = 1 << log2_chunk
    if preferred <= 0 or preferred % chunk:
        raise ValueError("the part size must be a positive multiple of the chunk size")
    needed = -(-plaintext_bytes // (MAX_PARTS - 1))
    needed = -(-needed // chunk) * chunk
    return max(preferred, needed)


def new_upload_header(kek: Kek, *, object_id: uuid.UUID, role: Role = Role.ORIGINAL) -> bytes:
    """Start a resumable upload: a fresh DEK, returned only wrapped inside the 108-byte header.

    Store the header with the session (``uploads.crypto_header``); it becomes
    ``stored_objects.crypto_header`` on completion. Writers always use 64 KiB chunks.
    """
    header, _cipher = new_header(kek, role=role, object_id=object_id)
    return header.encode()


@dataclass(frozen=True, slots=True)
class PartRecord:
    """What the write-ahead ledger records for a part: plaintext SHA-256 and length."""

    sha256: bytes
    size: int

    def __post_init__(self) -> None:
        if len(self.sha256) != 32 or self.size < 0:
            raise ValueError("a part record is a 32-byte SHA-256 and a non-negative size")


class PartLedger(Protocol):
    """The durable, first-writer-wins record of each part's plaintext hash."""

    async def record_once(self, part_number: int, record: PartRecord) -> PartRecord:
        """Record ``record`` for ``part_number`` unless the part already has a record, and
        return the record that is stored (the earlier one, if there was one).

        It MUST be durable (committed) before it returns and MUST be first-writer-wins across
        concurrent callers and processes. Raise to refuse (for example, a closed session); the
        part is then not encrypted.
        """
        ...


class PartClaim:
    """A part's plaintext and its SHA-256, computed by ``PartSealer.claim``. Not yet recorded."""

    __slots__ = ("_plaintext", "_sealer", "part_number", "record")

    def __init__(
        self, sealer: "PartSealer", part_number: int, plaintext: bytes, record: PartRecord
    ) -> None:
        self._sealer = sealer
        self.part_number = part_number
        self._plaintext: bytes | None = plaintext
        self.record = record

    def __repr__(self) -> str:
        return f"PartClaim(part={self.part_number}, size={self.record.size})"


class PartCommitment:
    """Proof that a part's plaintext matches the ledger's record. Sealed at most once."""

    __slots__ = ("_plaintext", "_sealer", "part_number", "record")

    def __init__(self, claim: PartClaim, plaintext: bytes) -> None:
        self._sealer = claim._sealer
        self.part_number = claim.part_number
        self.record = claim.record
        self._plaintext: bytes | None = plaintext

    @property
    def plaintext(self) -> memoryview:
        """The committed bytes (read-only), for example to feed a running whole-file hash."""
        if self._plaintext is None:
            raise RuntimeError("this part has been sealed")
        return memoryview(self._plaintext)

    def __repr__(self) -> str:
        return f"PartCommitment(part={self.part_number}, size={self.record.size})"


class PartSealer:
    """Encrypts the parts of one upload session, under the DEK wrapped in its header.

    Construct it for each request from the stored header; it checks the header against
    ``expect`` before unwrapping anything, like every reader (design 3.4).
    """

    __slots__ = ("_cipher", "_poisoned", "header", "header_bytes", "plan")

    def __init__(self, header_bytes: bytes, kek: Kek, expect: Expect, plan: PartPlan) -> None:
        self.header, self._cipher = open_header(header_bytes, kek, expect)
        if self.header.log2_chunk != plan.log2_chunk:
            raise ValueError("the plan's chunk size differs from the header's")
        self.header_bytes = bytes(header_bytes)
        self.plan = plan
        self._poisoned = False

    def __repr__(self) -> str:
        return f"PartSealer(object_id={self.header.object_id})"

    def claim(self, part_number: int, plaintext: bytes) -> PartClaim:
        """Check the part's length and hash it. CPU only: safe to run in a worker thread.

        ``plaintext`` must be ``bytes``: a mutable buffer could change between hashing and
        encryption.
        """
        if type(plaintext) is not bytes:
            raise TypeError("part plaintext must be immutable bytes")
        expected = self.plan.part_length(part_number)
        if len(plaintext) != expected:
            raise PartSizeError(
                f"part {part_number} must be {expected} bytes, got {len(plaintext)}"
            )
        record = PartRecord(hashlib.sha256(plaintext).digest(), len(plaintext))
        return PartClaim(self, part_number, plaintext, record)

    async def commit(self, claim: PartClaim, ledger: PartLedger) -> PartCommitment:
        """Record the claim in the write-ahead ledger, then compare with what it holds.

        Raises ``PartMismatch`` (and refuses every later call on this sealer) if the ledger
        already held a different hash or length for the part. Whatever the ledger raises
        propagates; in every failure case nothing has been encrypted.
        """
        if claim._sealer is not self:
            raise ValueError("this claim belongs to another sealer")
        plaintext = claim._plaintext
        if plaintext is None:
            raise RuntimeError("this claim has already been committed")
        if self._poisoned:
            raise PartMismatch(claim.part_number)
        claim._plaintext = None  # single use, and the commitment holds the only reference
        stored = await ledger.record_once(claim.part_number, claim.record)
        if stored != claim.record:
            self._poisoned = True
            raise PartMismatch(claim.part_number)
        return PartCommitment(claim, plaintext)

    def seal(self, commitment: PartCommitment) -> bytes:
        """Encrypt a committed part: the bytes it adds to the object. CPU only.

        Single use: the commitment drops its plaintext. Sealing the same bytes again (after a
        failed bucket write) needs a new ``claim`` and ``commit``; the ciphertext is identical.
        """
        if commitment._sealer is not self:
            raise ValueError("this commitment belongs to another sealer")
        plaintext = commitment._plaintext
        if plaintext is None:
            raise RuntimeError("this part has already been sealed")
        commitment._plaintext = None
        n = commitment.part_number
        plan = self.plan
        c = plan.chunk_size
        last_chunk = plan.chunk_count - 1
        out = bytearray(plan.ciphertext_part_length(n))
        pos = 0
        if n == 1:
            out[:HEADER_LEN] = self.header_bytes
            pos = HEADER_LEN
        view = memoryview(plaintext)
        for k, index in enumerate(plan.chunk_range(n)):
            sealed = self._cipher.seal(index, index == last_chunk, view[k * c : (k + 1) * c])
            out[pos : pos + len(sealed)] = sealed
            pos += len(sealed)
        del view, plaintext
        if pos != len(out):  # pragma: no cover - arithmetic invariant
            raise AssertionError("part length arithmetic is wrong")
        return bytes(out)
