"""``openphotos keys init`` and ``openphotos keys check`` (CF-2): no database, bucket or network.

The full external-key setup with a key from ``keys init`` (wizard, confirmation, encrypt and
decrypt after a restart) is in tests/keys/test_external_key.py.
"""

import io
import uuid

import pytest

from openphotos import cli
from openphotos.crypto.keks import Kek, KekKind, unwrap_kek, wrap_kek
from openphotos.crypto.master import ENV_KEY, ENV_KEY_FILE, MasterKey
from openphotos.crypto.ophe import Expect, ObjectEncryptor, Role, decrypt_object
from openphotos.keys.kit import kit_groups


def run(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    code = cli.main(argv)
    out, err = capsys.readouterr()
    return code, out, err


@pytest.fixture(autouse=True)
def no_settings_or_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """init and check must not read settings (and so never the database or the bucket)."""

    def refuse() -> None:
        raise AssertionError("keys init/check must not load settings")

    monkeypatch.setattr(cli, "get_settings", refuse)
    monkeypatch.delenv(ENV_KEY, raising=False)
    monkeypatch.delenv(ENV_KEY_FILE, raising=False)
    monkeypatch.setenv("OPENPHOTOS_DATABASE_URL", "postgresql+psycopg://nobody@127.0.0.1:1/none")


def value_of(output: str) -> str:
    lines = [line for line in output.splitlines() if line and not line.startswith("#")]
    assert len(lines) == 1, "exactly one line is not a comment"
    name, _, value = lines[0].partition("=")
    assert name == ENV_KEY
    return value


def test_init_prints_a_new_key_once_with_its_kit_and_a_warning(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, out, err = run(["keys", "init"], capsys)
    assert code == 0 and err == ""
    value = value_of(out)
    master = MasterKey.from_kit(value)
    assert f"Key id: {master.key_id_hex}" in out
    assert out.count(value) == 2  # the kit for the person, and the value line
    for n, group in enumerate(kit_groups(value), start=1):
        assert f"{n:>2} {group}" in out  # numbered, as the wizard asks for them
    assert "nobody can recover your photos" in out
    assert "shown only this once" in out
    # Every run is a new key.
    _, again, _ = run(["keys", "init"], capsys)
    assert value_of(again) != value


def test_init_round_trips_through_check_and_actual_encryption(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, out, _ = run(["keys", "init"], capsys)
    value = value_of(out)
    mkid = MasterKey.from_kit(value).key_id_hex

    # check, from the environment as the containers get it: the key id, never the key.
    monkeypatch.setenv(ENV_KEY, value)
    code, checked, err = run(["keys", "check"], capsys)
    assert code == 0, err
    assert mkid in checked and ENV_KEY in checked
    assert value not in checked and value not in err
    for group in kit_groups(value):
        assert group not in checked

    # check --stdin takes the whole init output, or just the value.
    for text in (out, value, value + "\n"):
        monkeypatch.setattr("sys.stdin", io.StringIO(text))
        code, checked, _ = run(["keys", "check", "--stdin"], capsys)
        assert code == 0 and mkid in checked and value not in checked

    # The loaded key encrypts and decrypts: wrap a library key, then an object under it, and
    # read both back with a key parsed again from the same value (a restart).
    instance_id, library_id, object_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    first = MasterKey.from_kit(value)
    lk = Kek.generate(KekKind.LIBRARY, library_id, 1)
    wrapped = wrap_kek(first, lk, instance_id=instance_id)
    encryptor = ObjectEncryptor(lk, role=Role.ORIGINAL, object_id=object_id)
    ciphertext = encryptor.encrypt_bytes(b"an original photo")

    again = MasterKey.from_kit(value_of(out))
    lk2 = unwrap_kek(
        again,
        wrapped,
        instance_id=instance_id,
        kind=KekKind.LIBRARY,
        owner_id=library_id,
        version=1,
    )
    expect = Expect.for_kek(lk2, role=Role.ORIGINAL, object_id=object_id)
    assert decrypt_object(ciphertext, lk2, expect) == b"an original photo"


def swap_two(value: str) -> str:
    """Two neighbours in the wrong order. The key is random, so look for a pair that differs
    (a fixed position holds the same character twice in one key of 32), and not a separator."""
    i = next(i for i in range(12, len(value) - 1)
             if value[i] != value[i + 1] and "-" not in value[i : i + 2])  # fmt: skip
    return value[:i] + value[i + 1] + value[i] + value[i + 2 :]


@pytest.mark.parametrize(
    "mangle",
    [
        pytest.param(lambda v: v[:-6], id="truncated"),
        pytest.param(lambda v: v[: len(v) // 2], id="half"),
        pytest.param(lambda v: v[:-1] + ("A" if v[-1] != "A" else "B"), id="typo"),
        pytest.param(swap_two, id="swapped"),
        pytest.param(lambda v: "x" + v, id="prefix"),
        pytest.param(lambda v: v.encode().hex(), id="hex"),
        pytest.param(lambda v: "   ", id="blank"),
    ],
)
def test_check_refuses_a_wrong_truncated_or_garbled_value(
    mangle, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, out, _ = run(["keys", "init"], capsys)
    value = value_of(out)
    bad = mangle(value)
    assert bad != value
    monkeypatch.setenv(ENV_KEY, bad)
    code, checked, err = run(["keys", "check"], capsys)
    assert code == cli.EXIT_ERROR and checked == ""
    assert "master_key_damaged" in err
    assert value not in err and (not bad.strip() or bad not in err)
    monkeypatch.delenv(ENV_KEY)
    monkeypatch.setattr("sys.stdin", io.StringIO(bad))
    code, _, err = run(["keys", "check", "--stdin"], capsys)
    assert code == cli.EXIT_ERROR and "master_key_damaged" in err


def test_check_refuses_both_variables_and_none(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    _, out, _ = run(["keys", "init"], capsys)
    monkeypatch.setenv(ENV_KEY, value_of(out))
    monkeypatch.setenv(ENV_KEY_FILE, str(tmp_path / "master.key"))
    code, _, err = run(["keys", "check"], capsys)
    assert code == cli.EXIT_ERROR and "master_key_conflict" in err
    monkeypatch.delenv(ENV_KEY)
    monkeypatch.delenv(ENV_KEY_FILE)
    code, _, err = run(["keys", "check"], capsys)
    assert code == cli.EXIT_ERROR and "master_key_missing" in err


def test_check_reads_a_key_file_too(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    master, kit = MasterKey.generate()
    path = tmp_path / "master.key"
    path.write_text(f"# comment\n{kit}\n")
    path.chmod(0o600)
    monkeypatch.setenv(ENV_KEY_FILE, str(path))
    code, out, _ = run(["keys", "check"], capsys)
    assert code == 0 and master.key_id_hex in out and str(path) in out and kit not in out
