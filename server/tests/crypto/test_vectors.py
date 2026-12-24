"""Every value in docs/design/encryption-vectors/vectors.json, reproduced by openphotos.crypto.

The reference model in docs/design is not imported: the library computes each value from the
fixed inputs in the design (section 9.1) and must match the JSON byte for byte.
"""

import hashlib
import uuid
from typing import Any

import pytest
from cryptokit import (
    CREDENTIALS_JSON,
    INSTANCE_ID,
    KEK_WRAP_NONCE,
    LIBRARY_ID,
    LK1,
    LK2,
    MASTER_KEY,
    SECRET_NONCE,
    SK1,
    STORAGE_CONFIG_ID,
    collect,
    dek_for,
    encryptor,
    expect,
    fixed_random,
    lk,
    load_vectors,
    obj_id,
    pattern,
    stream_of,
)

from openphotos.crypto import (
    EncryptedStore,
    Kek,
    KekKind,
    MasterKey,
    Role,
    VectorKind,
    VectorSealer,
    decrypt_object,
    kit_decode,
    kit_encode,
    open_secret,
    plan_range,
    seal_secret,
    storage_credentials_name,
    unwrap_kek,
    wrap_kek,
)
from openphotos.crypto.ophe import HEADER_LEN, derive_payload_key
from openphotos.storage import ByteRange, MemoryStore

V = load_vectors()
TAG = 16

# The plaintext of every object case, from the design's table (section 9.1).
OBJECT_INPUTS: dict[str, tuple[int, bytes]] = {
    "empty": (1, b""),
    "short": (2, b"OpenPhotos test vector: hello, bucket."),
    "small-chunks-3": (3, pattern(2 * 4096 + 100)),
    "exact-2-chunks": (4, pattern(2 * 65536)),
    "three-chunks": (5, pattern(2 * 65536 + 1000)),
}


def test_inputs_are_the_design_inputs() -> None:
    inputs = V["inputs"]
    assert V["format"] == "OPHE v1"
    assert bytes.fromhex(inputs["master_key"]) == MASTER_KEY
    assert bytes.fromhex(inputs["instance_id"]) == INSTANCE_ID.bytes
    assert bytes.fromhex(inputs["library_id"]) == LIBRARY_ID.bytes
    assert bytes.fromhex(inputs["library_key_v1"]) == LK1
    assert bytes.fromhex(inputs["library_key_v2"]) == LK2
    assert bytes.fromhex(inputs["system_key_v1"]) == SK1
    assert bytes.fromhex(inputs["kek_wrap_nonce"]) == KEK_WRAP_NONCE
    assert bytes.fromhex(inputs["secret_nonce"]) == SECRET_NONCE


def test_master_key_derivations_and_kit() -> None:
    mk = MasterKey(MASTER_KEY)
    want = V["master"]
    assert mk.k_wrap.hex() == want["key_wrap_subkey"]
    assert mk.k_secrets.hex() == want["secrets_subkey"]
    assert mk.key_id.hex() == want["master_key_id"]
    assert mk.key_id_hex == want["master_key_id"]
    assert kit_encode(MASTER_KEY) == want["recovery_kit"]
    assert kit_decode(want["recovery_kit"]) == MASTER_KEY
    assert MasterKey.from_kit(want["recovery_kit"]).key_id == mk.key_id


@pytest.mark.parametrize(
    ("name", "kind", "owner", "key"),
    [
        ("library_key_v1", KekKind.LIBRARY, LIBRARY_ID, LK1),
        ("system_key_v1", KekKind.SYSTEM, INSTANCE_ID, SK1),
    ],
)
def test_wrapped_keys(name: str, kind: KekKind, owner: uuid.UUID, key: bytes) -> None:
    mk = MasterKey(MASTER_KEY)
    with fixed_random({12: KEK_WRAP_NONCE}):
        blob = wrap_kek(mk, Kek(kind, owner, 1, key), instance_id=INSTANCE_ID)
    assert blob.hex() == V["wrapped_keys"][name]
    assert len(blob) == 69
    got = unwrap_kek(
        mk,
        bytes.fromhex(V["wrapped_keys"][name]),
        instance_id=INSTANCE_ID,
        kind=kind,
        owner_id=owner,
        version=1,
    )
    assert got.key == key
    assert (got.kind, got.owner_id, got.version) == (kind, owner, 1)


def test_sealed_credentials() -> None:
    mk = MasterKey(MASTER_KEY)
    want = V["secret"]
    name = storage_credentials_name(STORAGE_CONFIG_ID)
    assert name == want["name"]
    assert CREDENTIALS_JSON.decode() == want["plaintext"]
    with fixed_random({12: SECRET_NONCE}):
        blob = seal_secret(mk, CREDENTIALS_JSON, instance_id=INSTANCE_ID, name=name)
    assert blob.hex() == want["blob"]
    opened = open_secret(mk, bytes.fromhex(want["blob"]), instance_id=INSTANCE_ID, name=name)
    assert opened == CREDENTIALS_JSON


@pytest.mark.parametrize("want", V["vectors"], ids=lambda v: v["name"])
def test_sealed_vectors(want: dict[str, Any]) -> None:
    kek = lk(want["version"], {1: LK1, 2: LK2}[want["version"]])
    assert want["library_key"] == f"library_key_v{want['version']}"
    sealer = VectorSealer(kek)
    where: dict[str, Any] = {
        "kind": VectorKind(want["kind"]),
        "row_id": uuid.UUID(want["row_id"]),
        "part": want["part"],
        "model": want["model"],
    }
    plaintext = bytes.fromhex(want["plaintext"])
    with fixed_random({12: bytes.fromhex(want["nonce"])}):
        assert sealer.seal(plaintext, **where).hex() == want["sealed"]
    assert sealer.open(bytes.fromhex(want["sealed"]), **where) == plaintext


def _object_case(entry: dict[str, Any]) -> tuple[int, Role, bytes]:
    n, plaintext = OBJECT_INPUTS[entry["name"]]
    return n, Role.from_label(entry["role"]), plaintext


def test_every_object_vector_has_an_input() -> None:
    assert [o["name"] for o in V["objects"]] == list(OBJECT_INPUTS)


@pytest.mark.parametrize("entry", V["objects"], ids=[o["name"] for o in V["objects"]])
def test_object_vector(entry: dict[str, Any]) -> None:
    n, role, plaintext = _object_case(entry)
    log2 = entry["log2_chunk"]
    c = 1 << log2
    enc = encryptor(n, role, log2_chunk=log2)
    ct = enc.encrypt_bytes(plaintext)
    header = enc.header_bytes

    assert entry["object_id"] == str(obj_id(n))
    assert entry["dek"] == dek_for(n).hex()
    assert entry["plaintext_len"] == len(plaintext)
    assert entry["plaintext_sha256"] == hashlib.sha256(plaintext).hexdigest()
    assert header.hex() == entry["header"]
    assert ct[:HEADER_LEN] == header
    assert derive_payload_key(dek_for(n), header[:48]).hex() == entry["payload_key"]
    n_chunks = max(1, -(-len(plaintext) // c))
    assert n_chunks == entry["chunks"]
    assert len(ct) == entry["ciphertext_len"]
    assert hashlib.sha256(ct).hexdigest() == entry["ciphertext_sha256"]
    tags = []
    for i in range(n_chunks):
        start = HEADER_LEN + i * (c + TAG)
        size = min(c, len(plaintext) - i * c) + TAG
        tags.append(ct[start : start + size][-TAG:].hex())
    assert tags == entry["chunk_tags"]
    if "ciphertext" in entry:
        assert ct.hex() == entry["ciphertext"]
        assert plaintext.hex() == entry["plaintext"]
    assert decrypt_object(ct, lk(), expect(n, role)) == plaintext


@pytest.mark.anyio
@pytest.mark.parametrize("entry", V["objects"], ids=[o["name"] for o in V["objects"]])
async def test_object_vector_streaming(entry: dict[str, Any]) -> None:
    """The streaming encryptor and decryptor give the same bytes as the vectors."""
    n, role, plaintext = _object_case(entry)
    enc = encryptor(n, role, log2_chunk=entry["log2_chunk"])
    ct = await collect(enc.stream(stream_of(plaintext, 1000), size=len(plaintext)))
    assert hashlib.sha256(ct).hexdigest() == entry["ciphertext_sha256"]
    assert enc.plaintext_bytes == len(plaintext)


def _three_chunks() -> tuple[bytes, bytes, bytes]:
    n, plaintext = OBJECT_INPUTS["three-chunks"]
    enc = encryptor(n, Role.VIDEO720)
    return enc.header_bytes, enc.encrypt_bytes(plaintext), plaintext


def _byte_range(text: str) -> tuple[int, int]:
    assert text.startswith("bytes=")
    a, b = text.removeprefix("bytes=").split("-")
    return int(a), int(b)


@pytest.mark.anyio
async def test_range_vector() -> None:
    want = V["range"]
    assert want["object"] == "three-chunks"
    header, ct, plaintext = _three_chunks()
    a, b = _byte_range(want["plaintext_range"])
    plan = plan_range(a, b, len(plaintext), 16)
    assert (plan.first_chunk, plan.last_chunk) == (want["first_chunk"], want["last_chunk"])
    assert f"bytes={plan.ct_start}-{plan.ct_end}" == want["ciphertext_range"]
    assert (plan.skip, plan.length) == (want["skip"], want["length"])

    store = MemoryStore()
    key = f"d/00/{obj_id(5)}"
    await store.put(key, ct)
    got = await collect(
        await EncryptedStore(store).get_range(
            key,
            ByteRange(a, b),
            kek=lk(),
            expect=expect(5, Role.VIDEO720),
            header=header,
            plaintext_bytes=len(plaintext),
        )
    )
    assert got.hex() == want["plaintext"]
    assert got == plaintext[a : b + 1]


@pytest.mark.anyio
async def test_range_tail_vector() -> None:
    want = V["range_tail"]
    assert want["object"] == "three-chunks"
    header, ct, plaintext = _three_chunks()
    a, b = _byte_range(want["plaintext_range"])
    plan = plan_range(a, b, len(plaintext), 16)
    assert f"bytes={plan.ct_start}-{plan.ct_end}" == want["ciphertext_range"]
    assert plan.first_chunk == want["first_chunk"]
    assert plan.skip == want["skip"]
    store = MemoryStore()
    key = f"d/00/{obj_id(5)}"
    await store.put(key, ct)
    got = await collect(
        await EncryptedStore(store).get_range(
            key,
            ByteRange(a, b),
            kek=lk(),
            expect=expect(5, Role.VIDEO720),
            header=header,
            plaintext_bytes=len(plaintext),
        )
    )
    assert got == plaintext[a : b + 1]
