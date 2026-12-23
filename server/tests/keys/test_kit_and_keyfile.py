"""Kit confirmation challenges and the key file on disk."""

import os
import stat
import sys
from pathlib import Path

import pytest

from openphotos.crypto.master import MasterKey, kit_encode, load_master_key
from openphotos.keys import keyfile
from openphotos.keys.errors import KeyLifecycleError
from openphotos.keys.kit import MAX_FAILURES, Challenge, check_answers, kit_groups

KIT = kit_encode(bytes(range(32)))


def test_kit_has_twelve_groups_of_five() -> None:
    groups = kit_groups(KIT)
    assert len(groups) == 12
    assert all(len(g) == 5 for g in groups)
    assert "OPK1-" + "-".join(groups) == KIT


def test_challenge_picks_one_group_from_each_half() -> None:
    seen_first: set[int] = set()
    seen_second: set[int] = set()
    for _ in range(400):
        first, second = Challenge.new("setup", "00" * 8).groups
        assert 1 <= first <= 5
        assert 6 <= second <= 10
        seen_first.add(first)
        seen_second.add(second)
    # Never the checksum groups 11 and 12; every allowed group shows up.
    assert seen_first == {1, 2, 3, 4, 5}
    assert seen_second == {6, 7, 8, 9, 10}


def test_answers_are_checked_in_order_and_case_insensitively() -> None:
    g = kit_groups(KIT)
    assert check_answers(KIT, (2, 7), [g[1], g[6]])
    assert check_answers(KIT, (2, 7), [g[1].lower(), f" {g[6][:2]}-{g[6][2:]} "])
    assert not check_answers(KIT, (2, 7), [g[6], g[1]])
    assert not check_answers(KIT, (2, 7), [g[1]])
    assert not check_answers(KIT, (2, 7), [g[1], g[6][:4]])
    assert not check_answers(KIT, (2, 7), [g[1], "é" * 5])
    # The last eight characters (mostly checksum) are not what is asked for.
    assert not check_answers(KIT, (2, 7), [g[10], g[11]])


def test_failures_choose_new_groups_after_the_limit() -> None:
    challenge = Challenge("setup", (1, 6), "00" * 8)
    for _ in range(MAX_FAILURES - 1):
        challenge = challenge.failed()
        assert challenge.groups == (1, 6)
    challenge = challenge.failed()
    assert challenge.failures == 0  # a fresh challenge (its groups may repeat by chance)


def test_challenge_json_round_trip_and_validation() -> None:
    challenge = Challenge.new("rotation", "ab" * 8)
    assert Challenge.from_json(challenge.to_json()) == challenge
    assert Challenge.from_json(None) is None
    assert (
        Challenge.from_json({"purpose": "setup", "groups": [11, 12], "master_key_id": "x"}) is None
    )
    assert Challenge.from_json({"purpose": "other", "groups": [1, 6], "master_key_id": "x"}) is None
    assert Challenge.from_json({"groups": [1, 6]}) is None


# --- key file ---------------------------------------------------------------------------


def test_write_kit_file_creates_a_loadable_key(tmp_path: Path) -> None:
    master, kit = MasterKey.generate()
    path = tmp_path / "master.key"
    keyfile.write_kit_file(path, kit, instance_id="i", master_key_id=master.key_id_hex)
    loaded = load_master_key({"OPENPHOTOS_MASTER_KEY_FILE": str(path)})
    assert loaded.key_id == master.key_id
    text = path.read_text()
    assert text.count(kit) == 1
    assert "nobody can recover your photos" in text


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_key_file_mode_is_0600(tmp_path: Path) -> None:
    old = os.umask(0)
    try:
        path = tmp_path / "master.key"
        keyfile.write_kit_file(path, KIT, instance_id="i", master_key_id="m")
    finally:
        os.umask(old)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_write_kit_file_never_overwrites(tmp_path: Path) -> None:
    path = tmp_path / "master.key"
    path.write_text("something precious")
    with pytest.raises(KeyLifecycleError) as caught:
        keyfile.write_kit_file(path, KIT, instance_id="i", master_key_id="m")
    assert caught.value.code == "master_key_file_exists"
    assert path.read_text() == "something precious"


def test_read_kit_text_errors(tmp_path: Path) -> None:
    with pytest.raises(KeyLifecycleError) as caught:
        keyfile.read_kit_text(tmp_path / "missing")
    assert caught.value.code == "master_key_missing"
    two = tmp_path / "two"
    two.write_text(f"{KIT}\n{KIT}\n")
    with pytest.raises(KeyLifecycleError) as caught:
        keyfile.read_kit_text(two)
    assert caught.value.code == "master_key_damaged"
    damaged = tmp_path / "damaged"
    damaged.write_text(KIT[:-1] + ("A" if KIT[-1] != "A" else "B"))
    with pytest.raises(KeyLifecycleError) as caught:
        keyfile.read_master_key(damaged)
    assert caught.value.code == "master_key_damaged"
    assert KIT not in caught.value.message


def test_require_key_file(tmp_path: Path) -> None:
    with pytest.raises(KeyLifecycleError) as caught:
        keyfile.require_key_file({})
    assert caught.value.code == "master_key_file_unset"
    with pytest.raises(KeyLifecycleError) as caught:
        keyfile.require_key_file(
            {"OPENPHOTOS_MASTER_KEY": KIT, "OPENPHOTOS_MASTER_KEY_FILE": str(tmp_path / "k")}
        )
    assert caught.value.code == "master_key_external"
    assert caught.value.status == 409
    assert "OPENPHOTOS_MASTER_KEY_NEXT" in caught.value.message  # what to do instead
    assert KIT not in caught.value.message


def test_switch_to_next(tmp_path: Path) -> None:
    path = tmp_path / "master.key"
    path.write_text("old")
    keyfile.next_path(path).write_text("new")
    keyfile.switch_to_next(path)
    assert path.read_text() == "new"
    assert keyfile.prev_path(path).read_text() == "old"
    assert not keyfile.next_path(path).exists()
    # A leftover .prev blocks the next switch instead of being overwritten.
    keyfile.next_path(path).write_text("newer")
    with pytest.raises(KeyLifecycleError) as caught:
        keyfile.switch_to_next(path)
    assert caught.value.code == "rotation_cleanup_pending"
    assert keyfile.prev_path(path).read_text() == "old"


def test_switch_finishes_after_a_crash_between_the_renames(tmp_path: Path) -> None:
    path = tmp_path / "master.key"
    keyfile.prev_path(path).write_text("old")
    keyfile.next_path(path).write_text("new")
    keyfile.switch_to_next(path)  # no file at path: only the second rename is left
    assert path.read_text() == "new"
