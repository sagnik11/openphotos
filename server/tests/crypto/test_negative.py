"""The design's negative cases (section 9.2), each against the real library, plus extras.

Every case named in vectors.json["negative"] has a test here that must fail with the same error
class the design states (``FormatError`` for structure, ``AuthError`` for a failed tag; the
design's "InvalidTag" case is a raw GCM call, which this library reports as ``AuthError``).
"""

import dataclasses
from collections.abc import Callable

import pytest
from cryptokit import (
    INSTANCE_ID,
    LIBRARY_ID,
    LK1,
    LK2,
    MASTER_KEY,
    OTHER_LIBRARY_ID,
    build,
    collect,
    dek_for,
    encryptor,
    expect,
    flip,
    lk,
    load_vectors,
    obj_id,
    pattern,
    stream_of,
)

from openphotos.crypto import (
    AuthError,
    EncryptedStore,
    Expect,
    FormatError,
    Header,
    Kek,
    KekKind,
    MasterKey,
    Role,
    decrypt_object,
    decrypt_stream,
    kit_decode,
    kit_encode,
    open_secret,
    plan_range,
    seal_secret,
    unwrap_kek,
    wrap_kek,
)
from openphotos.crypto.ophe import HEADER_LEN, ChunkCipher, OpenedObject, derive_payload_key
from openphotos.storage import ByteRange, MemoryStore

C = 65536 + 16
PT3 = pattern(2 * 65536 + 1000)  # "three-chunks", object 5
PT2 = pattern(2 * 65536)  # "exact-2-chunks", object 4
H3, CT3 = build(5, Role.VIDEO720, PT3)
H2, CT2 = build(4, Role.ORIGINAL, PT2)
E3, E2 = expect(5, Role.VIDEO720), expect(4, Role.ORIGINAL)
CH = [CT3[HEADER_LEN + i * C : HEADER_LEN + (i + 1) * C] for i in range(3)]
HO, CTO = build(6, Role.VIDEO720, PT3[::-1])  # another object under the same library key
HDR3 = Header.parse(H3)


def header_with(**changes: object) -> bytes:
    return dataclasses.replace(HDR3, **changes).encode()  # pyright: ignore[reportArgumentType]


def bad_tail() -> bytes:
    """Two full non-final chunks and an empty final chunk: tags verify, structure must not."""
    cipher = ChunkCipher(derive_payload_key(dek_for(4), H2[:48]), H2)
    return (
        H2
        + cipher.seal(0, False, PT2[:65536])
        + cipher.seal(1, False, PT2[65536:])
        + cipher.seal(2, True, b"")
    )


def bad_flag() -> bytes:
    cipher = ChunkCipher(derive_payload_key(dek_for(4), H2[:48]), H2)
    return H2 + cipher.seal(0, True, PT2[:65536]) + cipher.seal(1, True, PT2[65536:])


async def range_decrypt(header: bytes, kek: Kek, exp: Expect, body: bytes, a: int, b: int) -> bytes:
    """Decrypt a range of ``body`` (chunks only, no header) using ``header`` from the database."""
    opened = OpenedObject(header, kek, exp)
    plan = plan_range(a, b, len(PT3), 16)
    start = plan.ct_start - HEADER_LEN
    source = stream_of(body[start : plan.ct_end - HEADER_LEN + 1])
    stream = opened.decrypt_range(source, plan, plaintext_len=len(PT3), source_has_header=False)
    return await collect(stream)


def kit_one_char_changed() -> str:
    kit = kit_encode(MASTER_KEY)
    return kit[:10] + ("A" if kit[10] != "A" else "B") + kit[11:]


def wrapped_lk1() -> bytes:
    mk = MasterKey(MASTER_KEY)
    return wrap_kek(mk, lk(), instance_id=INSTANCE_ID)


def rollback_v2() -> tuple[bytes, Kek, Expect]:
    kek2 = lk(2, LK2)
    enc = encryptor(5, Role.VIDEO720, kek=kek2, dek_n=55)
    return enc.header_bytes, kek2, expect(5, Role.VIDEO720, kek2)


SYNC_CASES: dict[str, tuple[Callable[[], object], type[Exception]]] = {
    "bit flip in fixed header (role byte)": (
        lambda: decrypt_object(flip(CT3, 7), lk(), E3),
        FormatError,
    ),
    "role changed to another valid role": (
        lambda: decrypt_object(
            header_with(role=Role.ORIGINAL) + CT3[HEADER_LEN:], lk(), expect(5, Role.ORIGINAL)
        ),
        AuthError,
    ),
    "object id changed in header": (
        lambda: decrypt_object(
            header_with(object_id=obj_id(99)) + CT3[HEADER_LEN:], lk(), expect(99, Role.VIDEO720)
        ),
        AuthError,
    ),
    "library id changed in header": (
        lambda: decrypt_object(
            header_with(owner_id=OTHER_LIBRARY_ID) + CT3[HEADER_LEN:],
            lk(owner=OTHER_LIBRARY_ID),
            expect(5, Role.VIDEO720, lk(owner=OTHER_LIBRARY_ID)),
        ),
        AuthError,
    ),
    "key version changed in header": (
        lambda: decrypt_object(
            header_with(kek_version=2) + CT3[HEADER_LEN:],
            lk(2, LK1),
            expect(5, Role.VIDEO720, lk(2, LK1)),
        ),
        AuthError,
    ),
    "bit flip in wrapped data key": (lambda: decrypt_object(flip(CT3, 70), lk(), E3), AuthError),
    "wrong library key (v2 for a v1 object)": (
        lambda: decrypt_object(CT3, lk(1, LK2), E3),
        AuthError,
    ),
    "non-zero reserved byte": (lambda: decrypt_object(flip(CT3, 46), lk(), E3), FormatError),
    "bad magic": (lambda: decrypt_object(flip(CT3, 0), lk(), E3), FormatError),
    "bit flip in chunk 1 body": (
        lambda: decrypt_object(flip(CT3, HEADER_LEN + C + 10), lk(), E3),
        AuthError,
    ),
    "bit flip in final tag": (lambda: decrypt_object(flip(CT3, len(CT3) - 1), lk(), E3), AuthError),
    "truncate: drop final chunk": (
        lambda: decrypt_object(CT3[: HEADER_LEN + 2 * C], lk(), E3),
        AuthError,
    ),
    "truncate: inside final chunk": (lambda: decrypt_object(CT3[:-100], lk(), E3), AuthError),
    "truncate: exact two-chunk object to one chunk": (
        lambda: decrypt_object(CT2[: HEADER_LEN + C], lk(), E2),
        AuthError,
    ),
    "truncate: header only": (lambda: decrypt_object(CT3[:HEADER_LEN], lk(), E3), FormatError),
    "reorder: swap chunks 0 and 1": (
        lambda: decrypt_object(H3 + CH[1] + CH[0] + CH[2], lk(), E3),
        AuthError,
    ),
    "extend: duplicate chunk 1": (
        lambda: decrypt_object(H3 + CH[0] + CH[1] + CH[1] + CH[2], lk(), E3),
        AuthError,
    ),
    "splice: chunk 1 from another object": (
        lambda: decrypt_object(
            H3 + CH[0] + CTO[HEADER_LEN + C : HEADER_LEN + 2 * C] + CH[2], lk(), E3
        ),
        AuthError,
    ),
    "swap: other object served under this object's key": (
        lambda: decrypt_object(CTO, lk(), E3),
        FormatError,
    ),
    "non-canonical: extra empty final chunk": (
        lambda: decrypt_object(bad_tail(), lk(), E2),
        FormatError,
    ),
    "chunk 0 marked final in a two-chunk object": (
        lambda: decrypt_object(bad_flag(), lk(), E2),
        AuthError,
    ),
    "wrong AAD: decrypt chunk 0 with the header of another object": (
        lambda: ChunkCipher(derive_payload_key(dek_for(5), H3[:48]), HO).open(0, False, CH[0]),
        AuthError,
    ),
    "recovery kit with one character changed": (
        lambda: kit_decode(kit_one_char_changed()),
        FormatError,
    ),
    "library key unwrapped for the wrong library id": (
        lambda: unwrap_kek(
            MasterKey(MASTER_KEY),
            wrapped_lk1(),
            instance_id=INSTANCE_ID,
            kind=KekKind.LIBRARY,
            owner_id=OTHER_LIBRARY_ID,
            version=1,
        ),
        AuthError,
    ),
    "secret opened under another name": (
        lambda: open_secret(
            MasterKey(MASTER_KEY),
            seal_secret(MasterKey(MASTER_KEY), b"x", instance_id=INSTANCE_ID, name="a"),
            instance_id=INSTANCE_ID,
            name="b",
        ),
        AuthError,
    ),
    "wrong master key": (
        lambda: unwrap_kek(
            MasterKey(bytes(32)),
            bytes([1]) + MasterKey(bytes(32)).key_id + wrapped_lk1()[9:],
            instance_id=INSTANCE_ID,
            kind=KekKind.LIBRARY,
            owner_id=LIBRARY_ID,
            version=1,
        ),
        AuthError,
    ),
}

ASYNC_CASES = {
    "swap with database header: chunks of another object",
    "rollback: old v1 ciphertext against the v2 database header",
}

DESIGN_CLASS = {"FormatError": FormatError, "AuthError": AuthError, "InvalidTag": AuthError}


def test_every_design_case_is_covered() -> None:
    names = [case["case"] for case in load_vectors()["negative"]]
    assert len(names) == 28
    assert set(names) == set(SYNC_CASES) | ASYNC_CASES


@pytest.mark.parametrize("name", list(SYNC_CASES))
def test_design_negative_case(name: str) -> None:
    fn, error = SYNC_CASES[name]
    design = {c["case"]: c["rejected_by"] for c in load_vectors()["negative"]}
    assert DESIGN_CLASS[design[name]] is error
    with pytest.raises(error):
        fn()


@pytest.mark.anyio
async def test_swap_with_database_header() -> None:
    """Chunks of another object decrypted with this object's database header."""
    with pytest.raises(AuthError):
        await range_decrypt(H3, lk(), E3, CTO[HEADER_LEN:], 0, len(PT3) - 1)


@pytest.mark.anyio
async def test_swap_with_database_header_through_the_store() -> None:
    """Another whole object at this key: the stored header differs, or a chunk fails."""
    store = MemoryStore()
    key = f"d/00/{obj_id(5)}"
    await store.put(key, CTO)
    enc = EncryptedStore(store)
    kw = {"kek": lk(), "expect": E3, "header": H3, "plaintext_bytes": len(PT3)}
    with pytest.raises(FormatError):  # range from chunk 0 compares the stored header
        await collect(await enc.get_range(key, ByteRange(0, 9), **kw))
    with pytest.raises(AuthError):  # a range in the middle needs no header and fails its tag
        await collect(await enc.get_range(key, ByteRange(70000, 70010), **kw))
    with pytest.raises(FormatError):
        await collect(await enc.get(key, **kw))


@pytest.mark.anyio
async def test_rollback_old_ciphertext_against_new_header() -> None:
    header_v2, kek2, exp2 = rollback_v2()
    with pytest.raises(AuthError):
        await range_decrypt(header_v2, kek2, exp2, CT3[HEADER_LEN:], 0, 9)
    with pytest.raises(AuthError):
        await range_decrypt(header_v2, kek2, exp2, CT3[HEADER_LEN:], 70000, 70010)
    store = MemoryStore()
    key = f"d/00/{obj_id(5)}"
    await store.put(key, CT3)
    enc = EncryptedStore(store)
    kw = {"kek": kek2, "expect": exp2, "header": header_v2, "plaintext_bytes": len(PT3)}
    with pytest.raises(FormatError):
        await collect(await enc.get(key, **kw))
    with pytest.raises(AuthError):
        await collect(await enc.get_range(key, ByteRange(70000), **kw))


# --- The same tampering through the streaming readers ----------------------------------------


STREAM_TAMPERING = {
    "bit flip in chunk 1 body": (flip(CT3, HEADER_LEN + C + 10), AuthError),
    "bit flip in final tag": (flip(CT3, len(CT3) - 1), AuthError),
    "drop final chunk": (CT3[: HEADER_LEN + 2 * C], AuthError),
    "cut inside final chunk": (CT3[:-100], AuthError),
    "header only": (CT3[:HEADER_LEN], FormatError),
    "cut inside the header": (CT3[:50], FormatError),
    "cut leaving less than a tag": (CT3[: HEADER_LEN + 2 * C + 5], FormatError),
    "swap chunks 0 and 1": (H3 + CH[1] + CH[0] + CH[2], AuthError),
    "duplicate chunk 1": (H3 + CH[0] + CH[1] + CH[1] + CH[2], AuthError),
    "drop chunk 1": (H3 + CH[0] + CH[2], AuthError),
    "splice chunk 1": (H3 + CH[0] + CTO[HEADER_LEN + C : HEADER_LEN + 2 * C] + CH[2], AuthError),
    "trailing garbage": (CT3 + b"\x00" * 20, AuthError),
}


@pytest.mark.anyio
@pytest.mark.parametrize("name", list(STREAM_TAMPERING))
async def test_streaming_reader_rejects_without_length(name: str) -> None:
    data, error = STREAM_TAMPERING[name]
    with pytest.raises(error):
        await collect(decrypt_stream(stream_of(data, 7777), lk(), E3))


@pytest.mark.anyio
@pytest.mark.parametrize("name", list(STREAM_TAMPERING))
async def test_streaming_reader_rejects_with_database_length(name: str) -> None:
    data, _ = STREAM_TAMPERING[name]
    opened = OpenedObject(H3, lk(), E3)
    with pytest.raises((FormatError, AuthError)):
        await collect(opened.decrypt_stream(stream_of(data, 7777), plaintext_len=len(PT3)))


@pytest.mark.anyio
async def test_streaming_reader_rejects_non_canonical_and_bad_flag() -> None:
    with pytest.raises(FormatError):
        await collect(decrypt_stream(stream_of(bad_tail()), lk(), E2))
    with pytest.raises(AuthError):
        await collect(decrypt_stream(stream_of(bad_flag()), lk(), E2))
    opened = OpenedObject(H2, lk(), E2)
    with pytest.raises(AuthError):  # the database length makes chunk 1 final; it was not
        await collect(opened.decrypt_stream(stream_of(bad_tail()), plaintext_len=len(PT2)))


@pytest.mark.anyio
async def test_wrong_database_length_is_rejected() -> None:
    opened = OpenedObject(H3, lk(), E3)
    for wrong in (len(PT3) - 1, len(PT3) + 1, 2 * 65536):
        with pytest.raises((FormatError, AuthError)):
            await collect(opened.decrypt_stream(stream_of(CT3), plaintext_len=wrong))


# --- Header, expectation and key checks -------------------------------------------------------


@pytest.mark.parametrize(
    ("offset", "value"),
    [(4, 2), (5, 2), (6, 11), (6, 21), (7, 0x09), (7, 0x00), (44, 0x03), (44, 0x80), (47, 1)],
    ids=[
        "version",
        "algorithm",
        "chunk-small",
        "chunk-large",
        "role",
        "role-0",
        "kind",
        "e2e",
        "rsv",
    ],
)
def test_header_field_validation(offset: int, value: int) -> None:
    bad = bytearray(H3)
    bad[offset] = value
    with pytest.raises(FormatError):
        Header.parse(bytes(bad))


def test_header_zero_key_version_and_lengths() -> None:
    bad = bytearray(H3)
    bad[40:44] = b"\x00\x00\x00\x00"
    with pytest.raises(FormatError):
        Header.parse(bytes(bad))
    for length in (0, 107, 109):
        with pytest.raises(FormatError):
            Header.parse((H3 + b"\x00")[:length])


def test_expectation_is_checked_before_any_key_is_used() -> None:
    """A mismatch raises FormatError even with a key that could not unwrap anything."""
    junk = lk(1, bytes(32))
    for wrong in (
        Expect(Role.ORIGINAL, LIBRARY_ID, obj_id(5), 1),
        Expect(Role.VIDEO720, OTHER_LIBRARY_ID, obj_id(5), 1),
        Expect(Role.VIDEO720, LIBRARY_ID, obj_id(6), 1),
        Expect(Role.VIDEO720, LIBRARY_ID, obj_id(5), 2),
        Expect(Role.VIDEO720, LIBRARY_ID, obj_id(5), 1, KekKind.SYSTEM),
    ):
        with pytest.raises(FormatError):
            OpenedObject(H3, junk, wrong)


def test_key_identity_must_match_the_header() -> None:
    for wrong in (lk(2, LK1), lk(owner=OTHER_LIBRARY_ID), Kek(KekKind.SYSTEM, LIBRARY_ID, 1, LK1)):
        with pytest.raises(FormatError):
            OpenedObject(H3, wrong, E3)


def test_wrapped_key_rejections() -> None:
    mk = MasterKey(MASTER_KEY)
    blob = wrapped_lk1()
    ok = {"instance_id": INSTANCE_ID, "kind": KekKind.LIBRARY, "owner_id": LIBRARY_ID, "version": 1}
    assert unwrap_kek(mk, blob, **ok).key == LK1  # pyright: ignore[reportArgumentType]
    with pytest.raises(FormatError):  # made under another master key: MKID differs
        unwrap_kek(MasterKey(bytes(32)), blob, **ok)  # pyright: ignore[reportArgumentType]
    with pytest.raises(FormatError):
        unwrap_kek(mk, blob[:-1], **ok)  # pyright: ignore[reportArgumentType]
    with pytest.raises(FormatError):
        unwrap_kek(mk, b"\x02" + blob[1:], **ok)  # pyright: ignore[reportArgumentType]
    for i in (9, 20, 21, 40, 68):  # nonce, ciphertext, tag
        with pytest.raises(AuthError):
            unwrap_kek(mk, flip(blob, i), **ok)  # pyright: ignore[reportArgumentType]
    for change in (
        {"version": 2},
        {"kind": KekKind.SYSTEM, "owner_id": INSTANCE_ID},
        {"instance_id": OTHER_LIBRARY_ID},
    ):
        with pytest.raises(AuthError):
            unwrap_kek(mk, blob, **{**ok, **change})  # pyright: ignore[reportArgumentType]


def test_sealed_secret_rejections() -> None:
    mk = MasterKey(MASTER_KEY)
    blob = seal_secret(mk, b"secret", instance_id=INSTANCE_ID, name="a")
    assert open_secret(mk, blob, instance_id=INSTANCE_ID, name="a") == b"secret"
    with pytest.raises(AuthError):
        open_secret(mk, blob, instance_id=OTHER_LIBRARY_ID, name="a")
    with pytest.raises(AuthError):
        open_secret(mk, flip(blob, len(blob) - 1), instance_id=INSTANCE_ID, name="a")
    with pytest.raises(FormatError):
        open_secret(MasterKey(bytes(32)), blob, instance_id=INSTANCE_ID, name="a")
    with pytest.raises(FormatError):
        open_secret(mk, blob[:20], instance_id=INSTANCE_ID, name="a")
    with pytest.raises(FormatError):
        open_secret(mk, b"\x02" + blob[1:], instance_id=INSTANCE_ID, name="a")


def test_system_key_owner_must_be_the_instance() -> None:
    mk = MasterKey(MASTER_KEY)
    with pytest.raises(ValueError, match="instance"):
        wrap_kek(mk, Kek(KekKind.SYSTEM, LIBRARY_ID, 1, LK1), instance_id=INSTANCE_ID)


def test_backups_and_only_backups_use_the_system_key() -> None:
    sk = Kek(KekKind.SYSTEM, INSTANCE_ID, 1, LK1)
    with pytest.raises(ValueError, match="system key"):
        encryptor(7, Role.ORIGINAL, kek=sk)
    with pytest.raises(ValueError, match="system key"):
        encryptor(7, Role.DB_BACKUP)
    enc = encryptor(7, Role.DB_BACKUP, kek=sk)
    ct = enc.encrypt_bytes(b"dump")
    assert decrypt_object(ct, sk, expect(7, Role.DB_BACKUP, sk)) == b"dump"
