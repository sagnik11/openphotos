"""Master-key loading, kit parsing, and keeping key material out of logs and errors."""

import base64
import logging
import os
import uuid
from pathlib import Path

import pytest
from cryptokit import (
    INSTANCE_ID,
    LIBRARY_ID,
    LK1,
    LK2,
    MASTER_KEY,
    SK1,
    build,
    collect,
    dek_for,
    expect,
    flip,
    lk,
    obj_id,
    stream_of,
)

from openphotos.crypto import (
    AuthError,
    CryptoError,
    EncryptedStore,
    FormatError,
    Kek,
    KekKind,
    MasterKey,
    MasterKeyError,
    Role,
    decrypt_object,
    kit_decode,
    kit_encode,
    load_master_key,
    open_secret,
    seal_secret,
    unwrap_kek,
    wrap_kek,
)
from openphotos.crypto.ophe import ChunkCipher, OpenedObject, derive_payload_key
from openphotos.storage import MemoryStore

KIT = kit_encode(MASTER_KEY)
MKID = MasterKey(MASTER_KEY).key_id_hex


# --- Kit string ------------------------------------------------------------------------------


def test_kit_shape() -> None:
    groups = KIT.split("-")
    assert groups[0] == "OPK1"
    assert len(groups) == 13
    assert all(len(g) == 5 for g in groups[1:])


@pytest.mark.parametrize(
    "variant",
    [
        KIT.lower(),
        KIT.replace("-", ""),
        KIT.replace("-", " "),
        "  " + KIT.replace("-", "\n") + "\n",
        KIT.replace("-", "--"),
    ],
)
def test_kit_parsing_ignores_case_spaces_and_hyphens(variant: str) -> None:
    assert kit_decode(variant) == MASTER_KEY


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "OPK2" + KIT[4:],
        "XXXX-" + KIT[5:],
        KIT[:-1],
        KIT + "A",
        KIT[:-1] + "1",  # not in the Base32 alphabet
        KIT[:-1] + ("B" if KIT[-1] == "A" else "A"),  # non-canonical trailing bits or bad checksum
        KIT.replace("A", "Ä", 1),
    ],
)
def test_kit_rejections(bad: str) -> None:
    with pytest.raises(FormatError):
        kit_decode(bad)


def test_kit_wrong_version_and_every_single_character_change() -> None:
    body = bytes([2]) + MASTER_KEY
    import hashlib

    payload = body + hashlib.sha256(b"OpenPhotos/v1/recovery-kit" + body).digest()[:4]
    other_version = "OPK1" + base64.b32encode(payload).decode().rstrip("=")
    with pytest.raises(FormatError, match="version"):
        kit_decode(other_version)
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
    compact = KIT.replace("-", "")
    for i in range(4, len(compact)):
        for ch in alphabet:
            if ch == compact[i]:
                continue
            with pytest.raises(FormatError):
                kit_decode(compact[:i] + ch + compact[i + 1 :])
            break  # one substitution per position keeps the test fast


def test_generate_returns_a_kit_that_loads_back() -> None:
    mk, kit = MasterKey.generate()
    assert MasterKey.from_kit(kit).key_id == mk.key_id
    assert kit not in repr(mk)


# --- Loading from file or environment ---------------------------------------------------------


def write(path: Path, text: str, mode: int = 0o600) -> Path:
    path.write_text(text, encoding="utf-8")
    path.chmod(mode)
    return path


def test_load_from_file(tmp_path: Path) -> None:
    path = write(tmp_path / "master.key", f"# OpenPhotos master key\n\n{KIT}\n\n# end\n")
    mk = load_master_key({"OPENPHOTOS_MASTER_KEY_FILE": str(path)})
    assert mk.key_id_hex == MKID


def test_load_from_file_with_bom_and_crlf(tmp_path: Path) -> None:
    path = tmp_path / "master.key"
    path.write_bytes(b"\xef\xbb\xbf" + KIT.encode() + b"\r\n")
    path.chmod(0o600)
    assert load_master_key({"OPENPHOTOS_MASTER_KEY_FILE": str(path)}).key_id_hex == MKID


def test_load_from_env() -> None:
    assert load_master_key({"OPENPHOTOS_MASTER_KEY": KIT}).key_id_hex == MKID
    assert load_master_key({"OPENPHOTOS_MASTER_KEY": KIT, "OPENPHOTOS_MASTER_KEY_FILE": ""})


def test_load_errors(tmp_path: Path) -> None:
    def code(env: dict[str, str]) -> str:
        with pytest.raises(MasterKeyError) as info:
            load_master_key(env)
        assert KIT not in str(info.value)
        assert MASTER_KEY.hex() not in str(info.value)
        return info.value.code

    good = write(tmp_path / "good.key", KIT)
    assert code({}) == "master_key_missing"
    assert code({"OPENPHOTOS_MASTER_KEY_FILE": str(tmp_path / "nope")}) == "master_key_missing"
    assert (
        code({"OPENPHOTOS_MASTER_KEY_FILE": str(good), "OPENPHOTOS_MASTER_KEY": KIT})
        == "master_key_conflict"
    )
    assert code({"OPENPHOTOS_MASTER_KEY_FILE": str(tmp_path)}) == "master_key_damaged"
    for name, text in [
        ("empty", ""),
        ("comments", "# only a comment\n"),
        ("two", f"{KIT}\n{KIT}\n"),
        ("typo", KIT[:10] + ("A" if KIT[10] != "A" else "B") + KIT[11:]),
        ("garbage", "hello"),
    ]:
        path = write(tmp_path / f"{name}.key", text)
        assert code({"OPENPHOTOS_MASTER_KEY_FILE": str(path)}) == "master_key_damaged", name
    binary = tmp_path / "binary.key"
    binary.write_bytes(b"\xff\xfe" + MASTER_KEY)
    assert code({"OPENPHOTOS_MASTER_KEY_FILE": str(binary)}) == "master_key_damaged"
    assert code({"OPENPHOTOS_MASTER_KEY": "OPK1-AAAAA"}) == "master_key_damaged"


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_load_permissions(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    for mode in (0o620, 0o602, 0o666):
        path = write(tmp_path / f"{mode:o}.key", KIT, mode)
        with pytest.raises(MasterKeyError) as info:
            load_master_key({"OPENPHOTOS_MASTER_KEY_FILE": str(path)})
        assert info.value.code == "master_key_permissions"
    readable = write(tmp_path / "readable.key", KIT, 0o644)
    with caplog.at_level(logging.WARNING, logger="openphotos.crypto"):
        assert load_master_key({"OPENPHOTOS_MASTER_KEY_FILE": str(readable)}).key_id_hex == MKID
    assert "readable by other users" in caplog.text


# --- Key material never appears in reprs, errors or logs ------------------------------------


def secret_strings() -> list[str]:
    mk = MasterKey(MASTER_KEY)
    keys = [MASTER_KEY, LK1, LK2, SK1, mk.k_wrap, mk.k_secrets, dek_for(5), dek_for(6)]
    _, ct = build(5, Role.VIDEO720, b"x")
    keys.append(derive_payload_key(dek_for(5), ct[:48]))
    out = [KIT, KIT.replace("-", "")[4:]]
    for key in keys:
        out += [key.hex(), key.hex().upper(), base64.b64encode(key).decode(), repr(key)[2:-1]]
    return out


def test_reprs_hide_key_material() -> None:
    mk = MasterKey(MASTER_KEY)
    header, _ = build(5, Role.VIDEO720, b"x")
    objects = [
        mk,
        lk(),
        Kek(KekKind.SYSTEM, INSTANCE_ID, 1, SK1),
        OpenedObject(header, lk(), expect(5, Role.VIDEO720)),
        ChunkCipher(derive_payload_key(dek_for(5), header[:48]), header),
    ]
    text = " ".join([repr(o) for o in objects] + [str(o) for o in objects])
    assert MKID in repr(mk)
    for secret in secret_strings():
        assert secret not in text


@pytest.mark.anyio
async def test_errors_and_logs_hold_no_key_material(caplog: pytest.LogCaptureFixture) -> None:
    mk = MasterKey(MASTER_KEY)
    header, ct = build(5, Role.VIDEO720, b"some plaintext")
    errors: list[CryptoError] = []

    def capture(fn: object) -> None:
        try:
            fn()  # pyright: ignore[reportCallIssue]
        except CryptoError as exc:
            errors.append(exc)
        else:
            raise AssertionError("expected a CryptoError")

    with caplog.at_level(logging.DEBUG):
        capture(lambda: decrypt_object(flip(ct, 70), lk(), expect(5, Role.VIDEO720)))
        capture(lambda: decrypt_object(flip(ct, len(ct) - 1), lk(), expect(5, Role.VIDEO720)))
        capture(lambda: decrypt_object(ct, lk(1, LK2), expect(5, Role.VIDEO720)))
        capture(lambda: decrypt_object(ct, lk(), expect(6, Role.VIDEO720)))
        capture(lambda: kit_decode(KIT[:-2] + "AA"))
        blob = wrap_kek(mk, lk(), instance_id=INSTANCE_ID)
        capture(
            lambda: unwrap_kek(
                mk,
                flip(blob, 30),
                instance_id=INSTANCE_ID,
                kind=KekKind.LIBRARY,
                owner_id=LIBRARY_ID,
                version=1,
            )
        )
        sealed = seal_secret(mk, b"credential", instance_id=INSTANCE_ID, name="n")
        capture(lambda: open_secret(mk, sealed, instance_id=INSTANCE_ID, name="m"))
        capture(lambda: load_master_key({"OPENPHOTOS_MASTER_KEY": KIT[:-1] + "B"}))

        store = MemoryStore()
        key = f"d/00/{obj_id(5)}"
        await store.put(key, ct[:50] + b"\x00" + ct[51:])
        try:
            await collect(
                await EncryptedStore(store).get(
                    key,
                    kek=lk(),
                    expect=expect(5, Role.VIDEO720),
                    header=header,
                    plaintext_bytes=14,
                )
            )
        except FormatError as exc:
            errors.append(exc)
        try:
            await collect(
                OpenedObject(header, lk(), expect(5, Role.VIDEO720)).decrypt_stream(
                    stream_of(flip(ct, len(ct) - 1))
                )
            )
        except AuthError as exc:
            errors.append(exc)

    assert len(errors) == 10
    assert "integrity error" in caplog.text
    text = caplog.text + " ".join(f"{e!r} {e} {e.__cause__!r} {e.__context__!r}" for e in errors)
    for secret in [*secret_strings(), "some plaintext", "credential"]:
        assert secret not in text
    for e in errors:
        assert e.__cause__ is None


def test_master_key_and_kek_cannot_be_pickled() -> None:
    import pickle

    with pytest.raises(TypeError):
        pickle.dumps(MasterKey(MASTER_KEY))
    with pytest.raises(TypeError):
        pickle.dumps(lk())


def test_bad_key_lengths() -> None:
    with pytest.raises(ValueError):
        MasterKey(bytes(31))
    with pytest.raises(ValueError):
        Kek(KekKind.LIBRARY, uuid.uuid4(), 1, bytes(16))
    with pytest.raises(ValueError):
        Kek(KekKind.LIBRARY, uuid.uuid4(), 0, bytes(32))
