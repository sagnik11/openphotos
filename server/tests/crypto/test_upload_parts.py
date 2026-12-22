"""Resumable-upload part encryption (design 7.1, OP-023): the write-ahead part hash and the
guarantee that no chunk nonce is ever used with two different plaintexts."""

import asyncio
import hashlib
import random
import tracemalloc
from collections import defaultdict
from collections.abc import Iterator
from typing import Any

import pytest
from anyio.lowlevel import checkpoint
from cryptokit import (
    C64,
    collect,
    dek_for,
    expect,
    fixed_random,
    lk,
    obj_id,
    payload,
    stream_of,
    wrap_nonce_for,
)

from openphotos.crypto import _primitives
from openphotos.crypto.errors import AuthError, FormatError
from openphotos.crypto.ophe import (
    HEADER_LEN,
    Header,
    ObjectEncryptor,
    OpenedObject,
    Role,
    decrypt_object,
    plan_range,
)
from openphotos.crypto.upload import (
    DEFAULT_PART_SIZE,
    MAX_PARTS,
    PartLedger,
    PartMismatch,
    PartPlan,
    PartRecord,
    PartSealer,
    PartSizeError,
    choose_part_size,
    new_upload_header,
)

pytestmark = pytest.mark.anyio

PART = 2 * C64  # small parts keep the tests fast; the arithmetic is the same at 8 MiB


class MemoryLedger:
    """First-writer-wins in one event loop; yields inside so concurrent callers interleave."""

    def __init__(self) -> None:
        self.records: dict[int, PartRecord] = {}
        self.calls = 0

    async def record_once(self, part_number: int, record: PartRecord) -> PartRecord:
        self.calls += 1
        await checkpoint()
        return self.records.setdefault(part_number, record)


class BrokenLedger:
    async def record_once(self, part_number: int, record: PartRecord) -> PartRecord:
        raise ConnectionError("database unavailable")


def header_for(n: int) -> bytes:
    """An upload header for test object ``n`` with the design's deterministic DEK."""
    with fixed_random({32: dek_for(n), 12: wrap_nonce_for(n)}):
        return new_upload_header(lk(), object_id=obj_id(n))


def sealer_for(n: int, plan: PartPlan, header: bytes | None = None) -> PartSealer:
    return PartSealer(header or header_for(n), lk(), expect(n, Role.ORIGINAL), plan)


async def send(sealer: PartSealer, ledger: PartLedger, part: int, data: bytes) -> bytes:
    commitment = await sealer.commit(sealer.claim(part, data), ledger)
    return sealer.seal(commitment)


def part_bytes(plan: PartPlan, data: bytes, part: int) -> bytes:
    start = plan.part_offset(part)
    return data[start : start + plan.part_length(part)]


class GcmSpy:
    """Records every AES-GCM encryption as (key, nonce, plaintext) and every decryption."""

    def __init__(self) -> None:
        self.encryptions: list[tuple[bytes, bytes, bytes]] = []

    def wrap(self, real: Any) -> Any:
        spy = self

        def factory(key: bytes) -> Any:
            inner = real(key)

            class Recording:
                def encrypt(self, nonce: bytes, data: Any, aad: bytes | None) -> bytes:
                    spy.encryptions.append((bytes(key), bytes(nonce), bytes(data)))
                    return inner.encrypt(nonce, data, aad)

                def decrypt(self, nonce: bytes, data: bytes, aad: bytes | None) -> bytes:
                    return inner.decrypt(nonce, data, aad)

            return Recording()

        return factory

    def reused_nonces(self) -> list[tuple[bytes, bytes]]:
        seen: dict[tuple[bytes, bytes], set[bytes]] = defaultdict(set)
        for key, nonce, data in self.encryptions:
            seen[(key, nonce)].add(data)
        return [kn for kn, values in seen.items() if len(values) > 1]


@pytest.fixture
def gcm_spy(monkeypatch: pytest.MonkeyPatch) -> Iterator[GcmSpy]:
    spy = GcmSpy()
    monkeypatch.setattr(_primitives, "aes_gcm", spy.wrap(_primitives.aes_gcm))
    yield spy


# --- Plan arithmetic --------------------------------------------------------------------------


def test_eight_mib_parts_match_the_design_numbers() -> None:
    plan = PartPlan(3 * DEFAULT_PART_SIZE + 5, DEFAULT_PART_SIZE)
    assert plan.chunks_per_part == 128
    assert plan.part_count == 4
    # Design 7.1 item 2: 128 x 65,552 = 8,390,656 bytes; part 1 also carries the header.
    assert plan.ciphertext_part_length(2) == 8_390_656
    assert plan.ciphertext_part_length(1) == 8_390_656 + HEADER_LEN
    assert plan.part_length(4) == 5
    assert plan.ciphertext_part_length(4) == 5 + 16
    assert sum(plan.ciphertext_part_length(i) for i in range(1, 5)) == plan.ciphertext_bytes


def test_part_size_grows_to_stay_within_the_part_limit() -> None:
    assert choose_part_size(10) == DEFAULT_PART_SIZE
    huge = 200 * 1024**3
    size = choose_part_size(huge)
    assert size % C64 == 0
    assert PartPlan(huge, size).part_count <= MAX_PARTS
    with pytest.raises(ValueError):
        choose_part_size(10, preferred=C64 + 1)


def test_equal_bucket_parts_have_the_design_numbers() -> None:
    x = 8_390_656
    plan = PartPlan(110 * DEFAULT_PART_SIZE - 5, DEFAULT_PART_SIZE, equal_parts=True)
    assert plan.bucket_part_size == x
    assert {plan.bucket_part_length(n) for n in range(1, 111)} == {x}
    assert [plan.carry_length(n) for n in (1, 109, 110)] == [HEADER_LEN, HEADER_LEN, 103]
    assert plan.bucket_part_count == 111
    # One or two parts, and sessions from before the equal cut: the client's parts as they are.
    old = PartPlan(3 * DEFAULT_PART_SIZE, DEFAULT_PART_SIZE)
    assert [old.bucket_part_length(n) for n in (1, 2, 3)] == [x + HEADER_LEN, x, x]
    assert old.bucket_part_count == 3 and old.carry_length(1) == 0


@pytest.mark.parametrize(
    "extra", [0, 1, C64 - 1, C64, PART - 125, PART - 124, PART - 109, PART - 1]
)
@pytest.mark.parametrize("full", [2, 3, 109])
def test_the_equal_cut_follows_the_rule_and_loses_nothing(full: int, extra: int) -> None:
    plan = PartPlan(full * PART + extra, PART, equal_parts=True)
    n = plan.part_count
    sizes = [plan.bucket_part_length(i) for i in range(1, n + 1)]
    if plan.carry_length(n):
        sizes.append(plan.carry_length(n))
    assert len(sizes) == plan.bucket_part_count
    assert sum(sizes) == plan.ciphertext_bytes
    assert set(sizes[:-1]) == {plan.bucket_part_size}
    assert 0 < sizes[-1] <= plan.bucket_part_size


def test_the_added_part_stays_within_the_part_limit() -> None:
    size = 9_999 * C64
    assert choose_part_size(size, C64) == C64
    assert PartPlan(size, C64, equal_parts=True).bucket_part_count == MAX_PARTS
    assert choose_part_size(size + 1, C64) == 2 * C64
    with pytest.raises(ValueError):
        PartPlan(MAX_PARTS * C64, C64, equal_parts=True)


def test_plan_validation() -> None:
    with pytest.raises(ValueError):
        PartPlan(10, C64 + 1)  # not a whole number of chunks
    with pytest.raises(ValueError):
        PartPlan(MAX_PARTS * C64 + 1, C64)  # too many parts
    with pytest.raises(ValueError):
        PartPlan(-1, C64)
    plan = PartPlan(3 * C64, C64)
    for bad in (0, 4):
        with pytest.raises(PartSizeError):
            plan.part_length(bad)


# --- Parts assemble into the one-pass object ----------------------------------------------------


@pytest.mark.parametrize(
    "size", [1, C64 - 1, C64, C64 + 1, PART - 1, PART, PART + 1, 3 * PART, 3 * PART + 17]
)
async def test_parts_out_of_order_assemble_to_the_one_pass_object(size: int) -> None:
    data = payload(size, seed=size)
    plan = PartPlan(size, PART)
    sealer = sealer_for(7, plan)
    ledger = MemoryLedger()
    order = list(range(1, plan.part_count + 1))
    random.Random(size).shuffle(order)  # noqa: S311 - test data
    parts = {n: await send(sealer, ledger, n, part_bytes(plan, data, n)) for n in order}
    assembled = b"".join(parts[n] for n in range(1, plan.part_count + 1))

    # Byte for byte what ObjectEncryptor writes with the same DEK and wrap nonce.
    with fixed_random({32: dek_for(7), 12: wrap_nonce_for(7)}):
        one_pass = ObjectEncryptor(lk(), role=Role.ORIGINAL, object_id=obj_id(7))
    assert assembled == one_pass.encrypt_bytes(data)
    assert len(assembled) == plan.ciphertext_bytes
    for n, ct in parts.items():
        assert len(ct) == plan.ciphertext_part_length(n)

    assert decrypt_object(assembled, lk(), expect(7, Role.ORIGINAL)) == data
    opened = OpenedObject(sealer.header_bytes, lk(), expect(7, Role.ORIGINAL))
    a, b = size // 3, max(size // 3, size - 2)
    rp = plan_range(a, b, size, 16)
    window = assembled[0 if rp.first_chunk == 0 else rp.ct_start : rp.ct_end + 1]
    got = await collect(
        opened.decrypt_range(
            stream_of(window),
            rp,
            plaintext_len=size,
            source_has_header=rp.first_chunk == 0,
        )
    )
    assert got == data[a : b + 1]


@pytest.mark.parametrize("size", [2 * PART + 1, 3 * PART, 3 * PART + 17, 4 * PART - 100])
async def test_equal_bucket_parts_join_to_the_same_object(size: int, gcm_spy: GcmSpy) -> None:
    data = payload(size, seed=size)
    plan = PartPlan(size, PART, equal_parts=True)
    ledger = MemoryLedger()
    count = plan.part_count
    # Every part from its own sealer, twice, last part first: a carry needs no other part.
    sealed: dict[int, bytes] = {}
    for n in [*range(count, 0, -1), *range(1, count + 1)]:
        ct = await send(sealer_for(7, plan), ledger, n, part_bytes(plan, data, n))
        assert sealed.setdefault(n, ct) == ct
    assert not gcm_spy.reused_nonces()
    carries = {0: b""} | {n: plan.carry(n, ct) for n, ct in sealed.items()}
    bucket = [plan.bucket_part(n, carries[n - 1], sealed[n]) for n in range(1, count + 1)]
    assert [len(b) for b in bucket] == [plan.bucket_part_length(n) for n in range(1, count + 1)]

    with fixed_random({32: dek_for(7), 12: wrap_nonce_for(7)}):
        one_pass = ObjectEncryptor(lk(), role=Role.ORIGINAL, object_id=obj_id(7))
    assert b"".join([*bucket, carries[count]]) == one_pass.encrypt_bytes(data)

    for wrong in (b"", carries[1][:-1]):
        with pytest.raises(ValueError):
            plan.bucket_part(2, wrong, sealed[2])


async def test_empty_object_is_one_empty_part() -> None:
    plan = PartPlan(0, PART)
    assert plan.part_count == 1
    sealer = sealer_for(8, plan)
    ct = await send(sealer, MemoryLedger(), 1, b"")
    assert len(ct) == HEADER_LEN + 16
    assert decrypt_object(ct, lk(), expect(8, Role.ORIGINAL)) == b""


async def test_new_upload_header_uses_a_fresh_data_key_each_time() -> None:
    first = new_upload_header(lk(), object_id=obj_id(9))
    second = new_upload_header(lk(), object_id=obj_id(9))
    h1, h2 = Header.parse(first), Header.parse(second)
    assert h1.wrapped_dek != h2.wrapped_dek
    assert h1.role is Role.ORIGINAL and h1.log2_chunk == 16
    plan = PartPlan(100, PART)
    data = payload(100)
    c1 = await send(sealer_for(9, plan, first), MemoryLedger(), 1, data)
    c2 = await send(sealer_for(9, plan, second), MemoryLedger(), 1, data)
    assert c1[HEADER_LEN:] != c2[HEADER_LEN:]


# --- The write-ahead hash -----------------------------------------------------------------------


async def test_identical_resend_is_idempotent_and_gives_identical_ciphertext() -> None:
    plan = PartPlan(3 * PART, PART)
    data = payload(3 * PART)
    ledger = MemoryLedger()
    first = await send(sealer_for(10, plan), ledger, 2, part_bytes(plan, data, 2))
    # Another request, another process: a new sealer from the same stored header.
    again = await send(sealer_for(10, plan), ledger, 2, part_bytes(plan, data, 2))
    assert first == again
    assert len(ledger.records) == 1


async def test_conflicting_resend_is_refused_before_anything_is_encrypted(
    gcm_spy: GcmSpy,
) -> None:
    plan = PartPlan(3 * PART, PART)
    data = payload(3 * PART)
    ledger = MemoryLedger()
    await send(sealer_for(11, plan), ledger, 2, part_bytes(plan, data, 2))
    recorded = ledger.records[2]
    sealer = sealer_for(11, plan)
    before = len(gcm_spy.encryptions)

    changed = bytearray(part_bytes(plan, data, 2))
    changed[5] ^= 0xFF
    claim = sealer.claim(2, bytes(changed))
    with pytest.raises(PartMismatch) as info:
        await sealer.commit(claim, ledger)
    assert info.value.part_number == 2
    # Unwrapping the header decrypts but never encrypts; no chunk was sealed.
    assert len(gcm_spy.encryptions) == before
    assert ledger.records[2] == recorded
    # The sealer refuses anything further, even the right bytes.
    with pytest.raises(PartMismatch):
        await sealer.commit(sealer.claim(2, part_bytes(plan, data, 2)), ledger)
    # A length change is a mismatch too (for the last, short part).
    short = PartPlan(2 * PART + 10, PART)
    ledger2 = MemoryLedger()
    ledger2.records[3] = PartRecord(recorded.sha256, 11)
    with pytest.raises(PartMismatch):
        await send(sealer_for(12, short), ledger2, 3, payload(10))


async def test_concurrent_different_bytes_for_one_part_only_one_wins(gcm_spy: GcmSpy) -> None:
    plan = PartPlan(2 * PART, PART)
    ledger = MemoryLedger()
    a, b = payload(PART, seed=1), payload(PART, seed=2)
    results = await asyncio.gather(
        send(sealer_for(13, plan), ledger, 1, a),
        send(sealer_for(13, plan), ledger, 1, b),
        return_exceptions=True,
    )
    assert sum(isinstance(r, bytes) for r in results) == 1
    assert sum(isinstance(r, PartMismatch) for r in results) == 1
    assert gcm_spy.reused_nonces() == []


async def test_a_ledger_failure_encrypts_nothing(gcm_spy: GcmSpy) -> None:
    plan = PartPlan(PART, PART)
    sealer = sealer_for(14, plan)
    claim = sealer.claim(1, payload(PART))
    before = len(gcm_spy.encryptions)
    with pytest.raises(ConnectionError):
        await sealer.commit(claim, BrokenLedger())
    assert len(gcm_spy.encryptions) == before
    with pytest.raises(RuntimeError):  # a claim is single use
        await sealer.commit(claim, MemoryLedger())


async def test_only_commitments_of_this_sealer_can_be_sealed_once() -> None:
    plan = PartPlan(PART, PART)
    sealer, other = sealer_for(15, plan), sealer_for(15, plan)
    commitment = await sealer.commit(sealer.claim(1, payload(PART)), MemoryLedger())
    with pytest.raises(ValueError):
        other.seal(commitment)
    with pytest.raises(ValueError):
        await other.commit(sealer.claim(1, payload(PART)), MemoryLedger())
    sealer.seal(commitment)
    with pytest.raises(RuntimeError):
        sealer.seal(commitment)
    with pytest.raises(RuntimeError):
        _ = commitment.plaintext


def test_claims_check_type_and_length() -> None:
    plan = PartPlan(PART + 3, PART)
    sealer = sealer_for(16, plan)
    with pytest.raises(TypeError):
        sealer.claim(1, bytearray(PART))  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        sealer.claim(1, memoryview(bytes(PART)))  # type: ignore[arg-type]
    with pytest.raises(PartSizeError):
        sealer.claim(1, bytes(PART - 1))
    with pytest.raises(PartSizeError):
        sealer.claim(2, bytes(4))
    with pytest.raises(PartSizeError):
        sealer.claim(3, b"")
    assert sealer.claim(2, bytes(3)).record.size == 3


def test_header_is_checked_before_the_key_is_used() -> None:
    plan = PartPlan(10, PART)
    header = header_for(17)
    with pytest.raises(FormatError):
        PartSealer(header, lk(), expect(18, Role.ORIGINAL), plan)  # another object id
    with pytest.raises(FormatError):
        PartSealer(header, lk(), expect(17, Role.THUMB256), plan)
    with pytest.raises(AuthError):
        wrong = lk(key=bytes(32))
        PartSealer(header, wrong, expect(17, Role.ORIGINAL, wrong), plan)
    with pytest.raises(ValueError):
        PartSealer(header, lk(), expect(17, Role.ORIGINAL), PartPlan(10, 1 << 12, log2_chunk=12))


def test_reprs_hold_no_key_material() -> None:
    sealer = sealer_for(19, PartPlan(10, PART))
    assert str(obj_id(19)) in repr(sealer)
    assert "redacted" in repr(sealer._cipher)


# --- The guarantee, exercised at random ---------------------------------------------------------


async def test_no_nonce_is_ever_used_with_two_plaintexts(gcm_spy: GcmSpy) -> None:
    """Random resends, conflicting resends and races across many sessions and sealer instances
    (each standing for another request or process): every (payload key, nonce) pair the cipher
    ever saw was used with exactly one plaintext, and every completed object decrypts."""
    rng = random.Random(2026)  # noqa: S311 - test data
    outcomes = {"stored": 0, "resent": 0, "mismatch": 0}
    for session in range(6):
        size = rng.randrange(1, 5 * PART)
        plan = PartPlan(size, PART)
        n = 100 + session
        header = header_for(n)
        data = payload(size, seed=session)
        ledger = MemoryLedger()
        stored: dict[int, bytes] = {}
        broken = False
        for _ in range(4 * plan.part_count + 4):
            part = rng.randrange(1, plan.part_count + 1)
            good = part_bytes(plan, data, part)
            bad = bytes(b ^ 0x5A for b in good) if good else None
            action = rng.random()
            if action < 0.15 and bad is not None:
                # Two requests for the same part race with different bytes.
                results = await asyncio.gather(
                    send(sealer_for(n, plan, header), ledger, part, good),
                    send(sealer_for(n, plan, header), ledger, part, bad),
                    return_exceptions=True,
                )
                for r in results:
                    if isinstance(r, PartMismatch):
                        outcomes["mismatch"] += 1
                    elif isinstance(r, bytes):
                        stored.setdefault(part, r)
                    else:
                        raise AssertionError(r)
                if ledger.records[part].sha256 != hashlib.sha256(good).digest():
                    broken = True  # the wrong bytes won the race: the session is dead
                    break
            elif action < 0.3 and bad is not None and part in ledger.records:
                with pytest.raises(PartMismatch):
                    await send(sealer_for(n, plan, header), ledger, part, bad)
                outcomes["mismatch"] += 1
            else:
                ct = await send(sealer_for(n, plan, header), ledger, part, good)
                if part in stored:
                    assert stored[part] == ct
                    outcomes["resent"] += 1
                else:
                    stored[part] = ct
                    outcomes["stored"] += 1
        if broken:
            continue
        for part in range(1, plan.part_count + 1):
            if part not in stored:
                stored[part] = await send(
                    sealer_for(n, plan, header), ledger, part, part_bytes(plan, data, part)
                )
        assembled = b"".join(stored[p] for p in range(1, plan.part_count + 1))
        assert decrypt_object(assembled, lk(), expect(n, Role.ORIGINAL)) == data

    assert outcomes["mismatch"] > 0 and outcomes["resent"] > 0
    assert gcm_spy.reused_nonces() == []
    chunk_encryptions = [e for e in gcm_spy.encryptions if len(e[2]) != 32]
    assert len(chunk_encryptions) > 50


# --- Memory -------------------------------------------------------------------------------------


async def test_sealing_a_part_needs_about_two_parts_of_memory() -> None:
    size = 4 * 1024 * 1024
    plan = PartPlan(3 * size, size)
    sealer = sealer_for(20, plan)
    data = bytes(size)
    ledger = MemoryLedger()
    tracemalloc.start()
    try:
        tracemalloc.reset_peak()
        claim = sealer.claim(2, data)
        commitment = await sealer.commit(claim, ledger)
        ct = sealer.seal(commitment)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert len(ct) == plan.ciphertext_part_length(2)
    # The output buffer and its bytes copy; the plaintext was allocated before measuring.
    assert peak < 2.2 * size, f"peak {peak} bytes"
