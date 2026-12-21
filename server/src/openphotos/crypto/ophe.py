"""The OPHE v1 object format (docs/design/encryption.md section 3).

::

    object  = header (108 bytes) ‖ chunk_0 ‖ … ‖ chunk_{n-1}
    F       = header[0:48]   (magic, version, algorithm, log2 chunk, role, owner id, object id,
                              KEK version, KEK kind, reserved)
    header  = F ‖ wrap_nonce (12) ‖ AES-256-GCM(KEK, wrap_nonce, DEK, "OpenPhotos/v1/dek-wrap" ‖ F)
    payload_key = HKDF-SHA256(DEK, salt = empty, info = "OpenPhotos/v1/payload-key" ‖ F)
    nonce_i = 0x00 × 7 ‖ u32(i) ‖ (0x01 if i = n−1 else 0x00)
    chunk_i = AES-256-GCM(payload_key, nonce_i, plaintext_i, AAD = header)

Plaintext chunks are ``C = 2^log2`` bytes (64 KiB for writers), every chunk but the last is full,
and an empty final chunk is allowed only for an empty plaintext (canonical encoding, 3.2).

Every function here releases a chunk's plaintext only after its tag verifies. Streaming readers
may already have released earlier, verified chunks when a later one fails (design 3.4 step 6):
consumers that need a whole object must discard their output on error.
"""

import contextlib
import logging
import struct
import uuid
from collections.abc import AsyncIterable, AsyncIterator
from dataclasses import dataclass
from enum import IntEnum

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from openphotos.crypto import _primitives as p
from openphotos.crypto.errors import FormatError
from openphotos.crypto.keks import Kek, KekKind, check_kek_version
from openphotos.storage.errors import InvalidRange, SizeMismatch

log = logging.getLogger("openphotos.crypto")

MAGIC = b"OPHE"
FORMAT_VERSION = 0x01
ALG_AES256GCM_HKDF_STREAM = 0x01
DEFAULT_LOG2_CHUNK = 16  # 64 KiB; writers MUST use this in v1
MIN_LOG2_CHUNK = 12  # readers accept 4 KiB ..
MAX_LOG2_CHUNK = 20  # .. 1 MiB
FIXED_HEADER_LEN = 48
HEADER_LEN = 108  # fixed header 48 + wrap nonce 12 + wrapped DEK 48
WRAPPED_DEK_LEN = p.KEY_LEN + p.TAG_LEN
MAX_PLAINTEXT = 1 << 40  # 1 TiB per object (design 3.3)
MAX_CHUNK_INDEX = 0xFFFFFFFF
_RESERVED = b"\x00\x00\x00"

L_DEK_WRAP = b"OpenPhotos/v1/dek-wrap"
L_PAYLOAD = b"OpenPhotos/v1/payload-key"


class Role(IntEnum):
    """Header byte 7. ``label`` is the ``stored_objects.role`` value."""

    ORIGINAL = 0x01
    THUMB256 = 0x02
    PREVIEW2048 = 0x03
    VIDEO720 = 0x04
    POSTER = 0x05
    FACECROP = 0x06
    THUMB_S = 0x07  # sized thumbnails (media/sizes.py): short edge 200 and 400 px
    THUMB_M = 0x08
    TILES = 0x09  # deep-zoom tile pack (OP-039): every tile of a photo's pyramid, one object
    DB_BACKUP = 0x40

    @property
    def label(self) -> str:
        return self.name.lower()

    @classmethod
    def from_label(cls, label: str) -> "Role":
        try:
            return cls[label.upper()]
        except KeyError:
            raise ValueError(f"unknown object role {label!r}") from None


# --- Header ---------------------------------------------------------------------------------


def _fixed_bytes(
    log2_chunk: int,
    role: Role,
    owner_id: uuid.UUID,
    object_id: uuid.UUID,
    kek_version: int,
    kek_kind: KekKind,
) -> bytes:
    return (
        MAGIC
        + bytes([FORMAT_VERSION, ALG_AES256GCM_HKDF_STREAM, log2_chunk, role])
        + owner_id.bytes
        + object_id.bytes
        + struct.pack(">I", kek_version)
        + bytes([kek_kind])
        + _RESERVED
    )


@dataclass(frozen=True, slots=True)
class Header:
    """A parsed, structurally valid v1 header."""

    log2_chunk: int
    role: Role
    owner_id: uuid.UUID  # library id, or the instance id for the system key
    object_id: uuid.UUID
    kek_version: int
    kek_kind: KekKind
    wrap_nonce: bytes
    wrapped_dek: bytes

    def __post_init__(self) -> None:
        if not MIN_LOG2_CHUNK <= self.log2_chunk <= MAX_LOG2_CHUNK:
            raise FormatError("chunk size out of range")
        Role(self.role)
        KekKind(self.kek_kind)
        check_kek_version(self.kek_version)
        if len(self.wrap_nonce) != p.NONCE_LEN or len(self.wrapped_dek) != WRAPPED_DEK_LEN:
            raise FormatError("bad wrap nonce or wrapped data key length")

    @property
    def chunk_size(self) -> int:
        return 1 << self.log2_chunk

    def fixed(self) -> bytes:
        """``F``, the first 48 bytes."""
        return _fixed_bytes(
            self.log2_chunk,
            self.role,
            self.owner_id,
            self.object_id,
            self.kek_version,
            self.kek_kind,
        )

    def encode(self) -> bytes:
        return self.fixed() + self.wrap_nonce + self.wrapped_dek

    @classmethod
    def parse(cls, data: bytes) -> "Header":
        """Parse exactly 108 bytes, rejecting anything a v1 reader does not know (3.4 step 1)."""
        if len(data) != HEADER_LEN:
            raise FormatError("short header" if len(data) < HEADER_LEN else "bad header length")
        if data[0:4] != MAGIC:
            raise FormatError("bad magic")
        if data[4] != FORMAT_VERSION:
            raise FormatError(f"unsupported format version {data[4]}")
        if data[5] != ALG_AES256GCM_HKDF_STREAM:
            raise FormatError(f"unsupported algorithm {data[5]}")
        if not MIN_LOG2_CHUNK <= data[6] <= MAX_LOG2_CHUNK:
            raise FormatError("chunk size out of range")
        try:
            role = Role(data[7])
        except ValueError:
            raise FormatError("unknown role") from None
        (kek_version,) = struct.unpack(">I", data[40:44])
        if kek_version == 0:
            raise FormatError("key version must be at least 1")
        try:
            kek_kind = KekKind(data[44])
        except ValueError:
            raise FormatError("unknown key kind") from None
        if data[45:48] != _RESERVED:
            raise FormatError("non-zero reserved bytes")
        return cls(
            log2_chunk=data[6],
            role=role,
            owner_id=uuid.UUID(bytes=bytes(data[8:24])),
            object_id=uuid.UUID(bytes=bytes(data[24:40])),
            kek_version=kek_version,
            kek_kind=kek_kind,
            wrap_nonce=bytes(data[48:60]),
            wrapped_dek=bytes(data[60:108]),
        )


@dataclass(frozen=True, slots=True)
class Expect:
    """What the caller (the database row, or for recovery the bucket key) says the object is."""

    role: Role
    owner_id: uuid.UUID
    object_id: uuid.UUID
    kek_version: int
    kek_kind: KekKind = KekKind.LIBRARY

    @classmethod
    def for_kek(cls, kek: Kek, *, role: Role, object_id: uuid.UUID) -> "Expect":
        return cls(role, kek.owner_id, object_id, kek.version, kek.kind)


def check_expectation(header: Header, expect: Expect, kek: Kek) -> None:
    """Design 3.4 step 2: before any key is touched, the header must be the requested object,
    and the key supplied must be the key that object names."""
    if (
        header.role,
        header.owner_id,
        header.object_id,
        header.kek_version,
        header.kek_kind,
    ) != (expect.role, expect.owner_id, expect.object_id, expect.kek_version, expect.kek_kind):
        raise FormatError(f"header does not match the requested object {expect.object_id}")
    if (kek.kind, kek.owner_id, kek.version) != (
        header.kek_kind,
        header.owner_id,
        header.kek_version,
    ):
        raise FormatError(f"the key supplied is not the key object {expect.object_id} uses")


# --- Sizes and nonces -----------------------------------------------------------------------


def chunk_count(plaintext_len: int, chunk_size: int) -> int:
    """``n = max(1, ⌈L / C⌉)``."""
    return max(1, -(-plaintext_len // chunk_size))


def ciphertext_length(plaintext_len: int, chunk_size: int) -> int:
    """``108 + L + 16·n``."""
    check_plaintext_len(plaintext_len)
    return HEADER_LEN + plaintext_len + p.TAG_LEN * chunk_count(plaintext_len, chunk_size)


def plaintext_length(ciphertext_len: int, chunk_size: int) -> int:
    """Inverse of ``ciphertext_length``; ``FormatError`` for a length no canonical object has."""
    body = ciphertext_len - HEADER_LEN
    if body < p.TAG_LEN:
        raise FormatError("object shorter than header + one tag")
    n = -(-body // (chunk_size + p.TAG_LEN))
    last = body - (n - 1) * (chunk_size + p.TAG_LEN)
    if n > 1 and last <= p.TAG_LEN:
        raise FormatError("non-canonical: empty final chunk after a full chunk")
    length = body - n * p.TAG_LEN
    if length > MAX_PLAINTEXT:
        raise FormatError("object too large")
    return length


def check_plaintext_len(plaintext_len: int) -> None:
    if not 0 <= plaintext_len <= MAX_PLAINTEXT:
        raise FormatError("plaintext length out of range")


def chunk_nonce(index: int, final: bool) -> bytes:
    if not 0 <= index <= MAX_CHUNK_INDEX:
        raise FormatError("chunk index out of range")
    return b"\x00" * 7 + struct.pack(">I", index) + (b"\x01" if final else b"\x00")


def derive_payload_key(dek: bytes, fixed: bytes) -> bytes:
    if len(fixed) != FIXED_HEADER_LEN:
        raise ValueError("the fixed header is 48 bytes")
    return p.hkdf_sha256(dek, L_PAYLOAD + fixed)


class ChunkCipher:
    """AES-256-GCM under one object's payload key, with the full header as associated data."""

    __slots__ = ("_aad", "_gcm")

    def __init__(self, payload_key: bytes, header: bytes) -> None:
        if len(header) != HEADER_LEN:
            raise ValueError("the header is 108 bytes")
        self._gcm: AESGCM = p.aes_gcm(payload_key)
        self._aad = bytes(header)

    def seal(self, index: int, final: bool, plaintext: bytes | bytearray | memoryview) -> bytes:
        return self._gcm.encrypt(chunk_nonce(index, final), plaintext, self._aad)

    def open(self, index: int, final: bool, ciphertext: bytes) -> bytes:
        """Decrypt and verify one chunk, or raise ``AuthError``."""
        return p.gcm_open(
            self._gcm, chunk_nonce(index, final), ciphertext, self._aad, f"chunk {index}"
        )

    def __repr__(self) -> str:
        return "ChunkCipher(<redacted>)"


# --- Encryption -----------------------------------------------------------------------------


async def _iter_plaintext(
    source: bytes | AsyncIterable[bytes], piece: int
) -> AsyncIterator[bytes | memoryview]:
    if isinstance(source, bytes | bytearray | memoryview):
        view = memoryview(source)
        for i in range(0, len(view), piece):
            yield view[i : i + piece]
        return
    async for chunk in source:
        if chunk:
            yield chunk


def new_header(
    kek: Kek, *, role: Role, object_id: uuid.UUID, log2_chunk: int = DEFAULT_LOG2_CHUNK
) -> tuple[Header, ChunkCipher]:
    """A fresh random DEK for a new object: its header (with the DEK wrapped under ``kek``) and
    the chunk cipher under its payload key. The DEK itself is not returned or kept.

    The only place a DEK is generated. ``ObjectEncryptor`` uses it for one-pass writes;
    ``openphotos.crypto.upload.new_upload_header`` for resumable uploads (design 7.1).
    """
    role = Role(role)
    if (role is Role.DB_BACKUP) != (kek.kind is KekKind.SYSTEM):
        raise ValueError("database backups, and only they, are written under the system key")
    if not MIN_LOG2_CHUNK <= log2_chunk <= MAX_LOG2_CHUNK:
        raise ValueError("chunk size out of range")
    fixed = _fixed_bytes(log2_chunk, role, kek.owner_id, object_id, kek.version, kek.kind)
    dek = p.random_bytes(p.KEY_LEN)
    wrap_nonce = p.random_bytes(p.NONCE_LEN)
    wrapped = p.aes_gcm(kek.key).encrypt(wrap_nonce, dek, L_DEK_WRAP + fixed)
    header = Header(
        log2_chunk, role, kek.owner_id, object_id, kek.version, kek.kind, wrap_nonce, wrapped
    )
    cipher = ChunkCipher(derive_payload_key(dek, fixed), header.encode())
    del dek
    return header, cipher


class ObjectEncryptor:
    """Encrypts one new object: a fresh random DEK, wrapped under ``kek`` into the header.

    Single use: every object write gets its own DEK (design 2.3), so a second call raises. The
    DEK itself is not kept; only the payload cipher derived from it is.
    """

    def __init__(
        self,
        kek: Kek,
        *,
        role: Role,
        object_id: uuid.UUID,
        log2_chunk: int = DEFAULT_LOG2_CHUNK,
    ) -> None:
        """``log2_chunk`` exists for the design's test vectors; writers MUST keep the default."""
        self.header, self._cipher = new_header(
            kek, role=role, object_id=object_id, log2_chunk=log2_chunk
        )
        self.header_bytes = self.header.encode()
        self._used = False
        #: Set when the whole plaintext has been encrypted.
        self.plaintext_bytes: int | None = None

    def _claim(self) -> None:
        if self._used:
            raise RuntimeError("an ObjectEncryptor encrypts exactly one object")
        self._used = True

    def encrypt_bytes(self, plaintext: bytes) -> bytes:
        """Encrypt a small object held in memory. Returns the whole object."""
        self._claim()
        check_plaintext_len(len(plaintext))
        c = self.header.chunk_size
        n = chunk_count(len(plaintext), c)
        view = memoryview(plaintext)
        parts = [self.header_bytes]
        parts += [self._cipher.seal(i, i == n - 1, view[i * c : (i + 1) * c]) for i in range(n)]
        self.plaintext_bytes = len(plaintext)
        return b"".join(parts)

    def stream(
        self, source: bytes | AsyncIterable[bytes], *, size: int | None = None
    ) -> AsyncIterator[bytes]:
        """Yield the header, then one ciphertext chunk at a time.

        Memory: at most one chunk plus one input piece is buffered. A chunk is emitted as soon as
        more input proves it is not the last; the last chunk is emitted at end of input with the
        final flag. ``size``, when given, must equal the plaintext length (``SizeMismatch``).
        """
        self._claim()
        if size is not None:
            check_plaintext_len(size)
        return self._stream(source, size)

    async def _stream(
        self, source: bytes | AsyncIterable[bytes], size: int | None
    ) -> AsyncIterator[bytes]:
        c = self.header.chunk_size
        yield self.header_bytes
        buf = bytearray()
        index = 0
        total = 0
        async for piece in _iter_plaintext(source, c):
            total += len(piece)
            if total > MAX_PLAINTEXT:
                raise FormatError("object too large")
            if size is not None and total > size:
                raise SizeMismatch(f"declared size {size} but received more bytes")
            buf += piece
            while len(buf) > c:  # more input follows, so this chunk is not the last
                yield self._cipher.seal(index, False, buf[:c])
                del buf[:c]
                index += 1
        if size is not None and total != size:
            raise SizeMismatch(f"declared size {size} but received {total} bytes")
        yield self._cipher.seal(index, True, buf)
        self.plaintext_bytes = total


# --- Decryption -----------------------------------------------------------------------------


class _Reader:
    """Exact-length reads over an async byte stream, buffering at most one request plus a piece."""

    def __init__(self, source: AsyncIterable[bytes]) -> None:
        self._it = aiter(source)
        self._buf = bytearray()
        self._eof = False

    async def _fill(self, n: int) -> None:
        while len(self._buf) < n and not self._eof:
            try:
                self._buf += await anext(self._it)
            except StopAsyncIteration:
                self._eof = True

    async def read(self, n: int) -> bytes:
        """Up to ``n`` bytes; fewer only at end of stream."""
        await self._fill(n)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    async def at_eof(self) -> bool:
        await self._fill(1)
        return not self._buf

    async def aclose(self) -> None:
        close = getattr(self._it, "aclose", None)
        if close is not None:
            with contextlib.suppress(Exception):
                await close()


def _unwrap_dek(kek: Kek, header: Header) -> bytes:
    return p.gcm_open(
        p.aes_gcm(kek.key),
        header.wrap_nonce,
        header.wrapped_dek,
        L_DEK_WRAP + header.fixed(),
        f"data key of object {header.object_id}",
    )


def open_header(header_bytes: bytes, kek: Kek, expect: Expect) -> tuple[Header, ChunkCipher]:
    """Parse a stored header, match it against ``expect`` (before any key is used), unwrap its
    DEK and return the chunk cipher under the payload key. Design 3.4 steps 1, 2, 4 and 5."""
    header = Header.parse(header_bytes)
    check_expectation(header, expect, kek)
    dek = _unwrap_dek(kek, header)
    cipher = ChunkCipher(derive_payload_key(dek, header.fixed()), bytes(header_bytes))
    del dek
    return header, cipher


@dataclass(frozen=True, slots=True)
class RangePlan:
    """The ciphertext to fetch for an inclusive plaintext range (design 3.5)."""

    first_chunk: int
    last_chunk: int
    ct_start: int  # inclusive offset in the stored object
    ct_end: int  # inclusive
    skip: int  # plaintext bytes to drop from the first decrypted chunk
    length: int  # plaintext bytes to return


def plan_range(start: int, end: int, plaintext_len: int, log2_chunk: int) -> RangePlan:
    """Map plaintext bytes ``[start, end]`` (inclusive) to the covering chunks.

    ``InvalidRange`` unless ``0 <= start <= end < plaintext_len``; clamp ``end`` first.
    """
    check_plaintext_len(plaintext_len)
    if not MIN_LOG2_CHUNK <= log2_chunk <= MAX_LOG2_CHUNK:
        raise FormatError("chunk size out of range")
    if not 0 <= start <= end < plaintext_len:
        raise InvalidRange(
            f"plaintext range {start}-{end} cannot be satisfied for {plaintext_len} bytes"
        )
    c = 1 << log2_chunk
    i0, i1 = start // c, end // c
    ct_start = HEADER_LEN + i0 * (c + p.TAG_LEN)
    ct_end = min(HEADER_LEN + (i1 + 1) * (c + p.TAG_LEN), ciphertext_length(plaintext_len, c)) - 1
    return RangePlan(i0, i1, ct_start, ct_end, start - i0 * c, end - start + 1)


class OpenedObject:
    """A header that has been parsed, matched against the expectation, and whose data key has
    been unwrapped. Decrypts the body of that object, whole or by range."""

    __slots__ = ("_cipher", "header", "header_bytes")

    def __init__(self, header_bytes: bytes, kek: Kek, expect: Expect) -> None:
        self.header, self._cipher = open_header(header_bytes, kek, expect)
        self.header_bytes = bytes(header_bytes)

    def __repr__(self) -> str:
        return f"OpenedObject(object_id={self.header.object_id})"

    def open_chunk(self, index: int, final: bool, ciphertext: bytes) -> bytes:
        """Decrypt and verify one chunk of this object, or raise ``AuthError``."""
        return self._cipher.open(index, final, ciphertext)

    async def _check_stored_header(self, reader: _Reader) -> None:
        stored = await reader.read(HEADER_LEN)
        if stored != self.header_bytes:
            log.warning(
                "integrity error: bucket header differs from the database header",
                extra={"object_id": str(self.header.object_id)},
            )
            raise FormatError(
                f"integrity error: the stored header of object {self.header.object_id} "
                "differs from the expected header"
            )

    def decrypt_stream(
        self,
        source: AsyncIterable[bytes],
        *,
        plaintext_len: int | None = None,
        source_has_header: bool = True,
    ) -> AsyncIterator[bytes]:
        """Decrypt a whole object, yielding verified plaintext chunk by chunk.

        ``source`` is the stored object (with its header, which must equal this header) or, with
        ``source_has_header=False``, the chunks only. With ``plaintext_len`` (from
        ``stored_objects.plaintext_bytes``) the stream must be exactly that object; without it
        the final chunk is the one the stream ends on, and the length must be canonical.
        """
        if plaintext_len is not None:
            check_plaintext_len(plaintext_len)
        return self._decrypt_stream(source, plaintext_len, source_has_header)

    async def _decrypt_stream(
        self, source: AsyncIterable[bytes], plaintext_len: int | None, source_has_header: bool
    ) -> AsyncIterator[bytes]:
        reader = _Reader(source)
        try:
            if source_has_header:
                await self._check_stored_header(reader)
            async for piece in self._decrypt_body(reader, plaintext_len):
                yield piece
        finally:
            await reader.aclose()

    async def _decrypt_body(
        self, reader: _Reader, plaintext_len: int | None
    ) -> AsyncIterator[bytes]:
        c = self.header.chunk_size
        full = c + p.TAG_LEN
        if plaintext_len is not None:
            n = chunk_count(plaintext_len, c)
            for i in range(n):
                final = i == n - 1
                want = full if not final else plaintext_len - (n - 1) * c + p.TAG_LEN
                data = await reader.read(want)
                if len(data) != want:
                    raise FormatError(f"object {self.header.object_id} is truncated")
                yield self._cipher.open(i, final, data)
            if not await reader.at_eof():
                raise FormatError(f"object {self.header.object_id} has trailing data")
            return
        max_chunks = MAX_PLAINTEXT // c
        index = 0
        while True:
            if index >= max_chunks:
                raise FormatError("object too large")
            data = await reader.read(full)
            if len(data) < full or await reader.at_eof():
                if len(data) < p.TAG_LEN:
                    raise FormatError(f"object {self.header.object_id} is truncated")
                if index > 0 and len(data) == p.TAG_LEN:
                    raise FormatError("non-canonical: empty final chunk after a full chunk")
                yield self._cipher.open(index, True, data)
                return
            yield self._cipher.open(index, False, data)
            index += 1

    def decrypt_range(
        self,
        source: AsyncIterable[bytes],
        plan: RangePlan,
        *,
        plaintext_len: int,
        source_has_header: bool,
    ) -> AsyncIterator[bytes]:
        """Decrypt the chunks of ``plan`` and yield exactly the requested plaintext bytes.

        ``source`` holds stored bytes ``[plan.ct_start, plan.ct_end]``, or ``[0, plan.ct_end]``
        with ``source_has_header=True`` (then the stored header must equal this header).
        """
        check_plaintext_len(plaintext_len)
        if plan != plan_range(
            plan.first_chunk * self.header.chunk_size + plan.skip,
            plan.first_chunk * self.header.chunk_size + plan.skip + plan.length - 1,
            plaintext_len,
            self.header.log2_chunk,
        ):
            raise ValueError("range plan does not belong to this object")
        if source_has_header and plan.first_chunk != 0:
            raise ValueError("the header is only fetched with a range that starts at chunk 0")
        return self._decrypt_range(source, plan, plaintext_len, source_has_header)

    async def _decrypt_range(
        self,
        source: AsyncIterable[bytes],
        plan: RangePlan,
        plaintext_len: int,
        source_has_header: bool,
    ) -> AsyncIterator[bytes]:
        c = self.header.chunk_size
        n = chunk_count(plaintext_len, c)
        reader = _Reader(source)
        try:
            if source_has_header:
                await self._check_stored_header(reader)
            skip, remaining = plan.skip, plan.length
            for i in range(plan.first_chunk, plan.last_chunk + 1):
                final = i == n - 1
                want = c + p.TAG_LEN if not final else plaintext_len - (n - 1) * c + p.TAG_LEN
                data = await reader.read(want)
                if len(data) != want:
                    raise FormatError(f"object {self.header.object_id} is truncated")
                plain = self._cipher.open(i, final, data)
                piece = plain[skip : skip + remaining]
                skip = 0
                remaining -= len(piece)
                yield piece
            if remaining or not await reader.at_eof():
                raise FormatError(f"unexpected range length for object {self.header.object_id}")
        finally:
            await reader.aclose()


async def decrypt_stream(
    source: AsyncIterable[bytes], kek: Kek, expect: Expect, *, plaintext_len: int | None = None
) -> AsyncIterator[bytes]:
    """Decrypt a stored object whose header is read from the stream itself (recovery, 5.5).

    The header is still checked against ``expect`` before any key is used.
    """
    reader = _Reader(source)
    try:
        header_bytes = await reader.read(HEADER_LEN)
        opened = OpenedObject(header_bytes, kek, expect)
        if plaintext_len is not None:
            check_plaintext_len(plaintext_len)
        async for piece in opened._decrypt_body(reader, plaintext_len):
            yield piece
    finally:
        await reader.aclose()


def decrypt_object(ciphertext: bytes, kek: Kek, expect: Expect) -> bytes:
    """Decrypt a whole object held in memory, deriving its length from the ciphertext length.

    Order as in design 3.4: parse, match the expectation, check the length is canonical, then
    unwrap the data key and decrypt every chunk.
    """
    header_bytes = ciphertext[:HEADER_LEN]
    header = Header.parse(header_bytes)
    check_expectation(header, expect, kek)
    c = header.chunk_size
    pt_len = plaintext_length(len(ciphertext), c)
    opened = OpenedObject(header_bytes, kek, expect)
    n = chunk_count(pt_len, c)
    view = memoryview(ciphertext)
    out: list[bytes] = []
    for i in range(n):
        start = HEADER_LEN + i * (c + p.TAG_LEN)
        out.append(opened.open_chunk(i, i == n - 1, bytes(view[start : start + c + p.TAG_LEN])))
    return b"".join(out)
