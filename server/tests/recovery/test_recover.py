"""``openphotos recover`` without a server or a database (OP-065). The bucket is made by
``recoverykit``; one made by the real upload path is in tests/auth/test_recover_db.py."""

import errno
import json
import uuid
import warnings
from getpass import GetPassWarning
from pathlib import Path

import pytest
from recoverykit import Bucket, Library, everything, files, uuid7

from openphotos import cli
from openphotos.config import Settings
from openphotos.crypto.errors import MasterKeyError
from openphotos.crypto.master import MasterKey
from openphotos.recovery import bucket as recovery_bucket
from openphotos.recovery import dump, service
from openphotos.recovery.bucket import NoKeys, ReadOnlyStore
from openphotos.recovery.output import OutputError
from openphotos.recovery.service import Stop, size_text, summary_lines
from openphotos.storage.errors import NotSupported
from openphotos.storage.retry import RetryPolicy

pytestmark = pytest.mark.anyio
JPEG = b"\xff\xd8\xff\xe0"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(autouse=True)
def quick_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    quick = RetryPolicy(attempts=3, base_delay_s=0, max_delay_s=0)
    monkeypatch.setattr(recovery_bucket.read_from, "__kwdefaults__", {"retry": quick})


@pytest.fixture
async def bucket() -> Bucket:
    made = Bucket()
    await made.set_up()
    return made


@pytest.fixture
def out(tmp_path: Path) -> Path:
    folder = tmp_path / "out"
    folder.mkdir()
    return folder


def picture(seed: int, size: int = 3000) -> bytes:
    return JPEG + bytes([seed]) * size


def report(out: Path) -> str:
    return (out / "RECOVERY-REPORT.txt").read_text("utf-8")


# --- With a backup --------------------------------------------------------------------------------


async def test_names_dates_and_albums_come_from_the_backup(bucket: Bucket, out: Path) -> None:
    anna, bo = await bucket.library("Anna"), await bucket.library("Bo")
    first, second = uuid7(), uuid7()
    await anna.photo(picture(1), "IMG_1.JPG", id=first, favorite=True)
    await anna.photo(picture(2), "IMG_1.JPG", id=second, gps_lat="48.5", gps_lon="-2.25")
    await anna.rotate()  # an older key stays needed for the older files
    await anna.photo(picture(3), "old scan.jpg", taken_at_local=None, taken_at_utc=None)
    await anna.photo(picture(4), "gone.jpg", trashed_at="2024-09-01 00:00:00+00")
    await bo.photo(picture(1), "IMG_1.JPG")  # the same file, in another person's library
    album = uuid7()
    bucket.add(
        "albums",
        id=album,
        library_id=anna.id,
        name="Brittany: 2024/25",
        cover_asset_id=second,
        created_at="2024-08-02 09:00:00+00",
    )
    for asset, position in ((first, "2.5"), (second, "1")):
        when = "2024-08-02 09:00:00+00"
        bucket.add("album_assets", album_id=album, asset_id=asset, position=position, added_at=when)
    await bucket.back_up()

    summary = await bucket.recover(out)
    assert summary.complete and summary.recovered == 5 and summary.trashed == 1
    assert files(out) == {
        "Anna/photos/2024-07/IMG_1.JPG": picture(1),
        "Anna/photos/2024-07/IMG_1 (2).JPG": picture(2),
        "Anna/photos/no date/old scan.jpg": picture(3),
        "Anna/trash/2024-07/gone.jpg": picture(4),
        "Bo/photos/2024-07/IMG_1.JPG": picture(1),
    }
    # The time of the file is the time of the photo.
    assert (out / "Anna/photos/2024-07/IMG_1.JPG").stat().st_mtime == 1720974605

    about = json.loads((out / "Anna/photos/2024-07/IMG_1.JPG.json").read_text("utf-8"))
    assert about["format"] == "openphotos-photo" and about["favorite"] is True
    assert about["takenAt"]["local"] == "2024-07-14T18:30:05"
    assert about["albums"] == [{"id": str(album), "name": "Brittany: 2024/25"}]
    second_about = json.loads((out / "Anna/photos/2024-07/IMG_1 (2).JPG.json").read_text("utf-8"))
    assert second_about["location"]["lat"] == 48.5
    assert "GPSLongitude" in (out / "Anna/photos/2024-07/IMG_1 (2).JPG.xmp").read_text("utf-8")

    (listed,) = (out / "Anna/albums").iterdir()
    assert listed.name == "Brittany_ 2024_25.json"
    told = json.loads(listed.read_text("utf-8"))
    assert [p["path"] for p in told["photos"]] == [
        "photos/2024-07/IMG_1 (2).JPG",
        "photos/2024-07/IMG_1.JPG",
    ]
    assert [p["tie"] for p in told["photos"]] == [0, 0]
    assert told["cover"] == second_about["sha256"] and told["photosInAlbum"] == 2

    manifest = json.loads((out / "Anna/openphotos-export.json").read_text("utf-8"))
    assert manifest["format"] == "openphotos-export" and manifest["missing"] == []
    assert len(manifest["photos"]) == 3  # not the one in the trash
    for entry in manifest["photos"]:
        assert (out / "Anna" / entry["path"]).stat().st_size == entry["bytes"]
    assert "come from the database backup of" in report(out) and "Nothing is missing" in report(out)


async def test_says_exactly_what_is_missing_and_why(bucket: Bucket, out: Path) -> None:
    anna = await bucket.library("Anna")
    await anna.photo(picture(1), "good.jpg")
    bucket.store.damage(await anna.photo(picture(2, 200_000), "broken.jpg"), 150_000)
    bucket.store.remove(await anna.photo(picture(3), "gone.jpg"))
    bucket.store.remove(
        await anna.photo(picture(4), "binned.jpg", trashed_at="2024-09-01 00:00:00+00")
    )
    purged = await anna.photo(
        picture(5),
        "deleted.jpg",
        trashed_at="2024-09-01 00:00:00+00",
        purge_requested_at="2024-09-02 00:00:00+00",
    )
    await bucket.back_up()
    summary = await bucket.recover(out)
    assert not summary.complete
    assert (summary.recovered, summary.problems, summary.deleted) == (1, 3, 1)
    assert files(out) == {"Anna/photos/2024-07/good.jpg": picture(1)}
    text = report(out)
    assert "broken.jpg, taken 2024-07-14, of Anna: it is damaged" in text
    assert "gone.jpg, taken 2024-07-14, of Anna: it is not in the bucket\r\n" in text.replace(
        "\n", "\r\n"
    )
    assert "binned.jpg, taken 2024-07-14, of Anna: it is not in the bucket (it was in" in text
    assert "deleted.jpg" not in text and purged not in bucket.store.reads
    manifest = json.loads((out / "Anna/openphotos-export.json").read_text("utf-8"))
    assert manifest["missing"] == ["broken.jpg", "gone.jpg"]


async def test_files_the_backup_does_not_know(bucket: Bucket, out: Path) -> None:
    anna = await bucket.library("Anna")
    # Uploaded twice at the same moment: one object belongs to the photo, one is left over.
    await anna.photo(picture(1), "twice.jpg")
    await anna.photo(picture(1), "", known=False)
    # Its own object is damaged, and there is another one with the same content.
    bucket.store.damage(await anna.photo(picture(2), "saved.jpg"), 2000)
    await anna.photo(picture(2), "", known=False)
    # Uploaded after the backup, and while it was made.
    await anna.photo(picture(3), "", known=False)
    during, _ = await anna.put(picture(4))
    bucket.add("uploads", object_id=during, file_name="during.jpg")
    await bucket.store.put("o/readme.txt", b"not ours")
    await bucket.back_up()
    summary = await bucket.recover(out)
    assert summary.complete
    assert (summary.recovered, summary.unnamed, summary.others) == (4, 2, 1)
    names = files(out)
    assert names["Anna/photos/2024-07/twice.jpg"] == picture(1)
    assert names["Anna/photos/2024-07/saved.jpg"] == picture(2)
    assert names["Anna/photos/no date/during.jpg"] == picture(4)
    (hashed,) = [n for n, data in names.items() if data == picture(3)]
    assert hashed.startswith("Anna/photos/no date/") and hashed.endswith(".jpg")
    assert len(names) == 4
    # Nothing is fetched again.
    reads = len(bucket.store.reads)
    again = await bucket.recover(out)
    assert again.earlier == again.recovered == 4 and files(out) == names
    assert len(bucket.store.reads) == reads


async def test_the_newest_good_backup_is_used(bucket: Bucket, out: Path) -> None:
    anna = await bucket.library("Anna")
    await anna.photo(picture(1), "one.jpg")
    await bucket.back_up()
    bucket.store.damage(await bucket.back_up(), 1500)
    whole = bucket.dump()
    await bucket.back_up(whole[: whole.index("COPY public.assets") + 200])  # not all of it
    summary = await bucket.recover(out)
    assert summary.complete and list(files(out)) == ["Anna/photos/2024-07/one.jpg"]
    assert [why.split(" (")[0] for _, why in summary.backup.skipped] == [
        "its content is not as expected",
        "it is damaged",
    ]
    assert report(out).count("was skipped") == 2


async def test_backups_that_cannot_be_read_are_no_success(bucket: Bucket, out: Path) -> None:
    anna = await bucket.library("Anna")
    await anna.photo(picture(1), "one.jpg")
    bucket.store.damage(await bucket.back_up(), 1500)
    summary = await bucket.recover(out)
    assert not summary.complete and summary.recovered == 1 and summary.problems == 0
    assert "NAMES AND ALBUMS ARE NOT RESTORED" in report(out)


async def test_strange_names_in_the_bucket(bucket: Bucket, out: Path) -> None:
    """Ids whose time is in the year 10889."""
    await (await bucket.library("Anna")).photo(picture(1), "one.jpg")
    await bucket.back_up()
    strange = "ffffffff-ffff-4fff-8fff-ffffffffffff"
    await bucket.store.put(f"backups/{strange}", b"x" * 500)
    await bucket.store.put(f"o/ff/{strange}", b"x" * 500)
    summary = await bucket.recover(out)
    assert (summary.recovered, summary.problems) == (1, 1) and summary.backup.used is not None
    assert strange in report(out)


async def test_a_photo_that_was_trashed_or_deleted_between_two_runs(
    bucket: Bucket, out: Path
) -> None:
    anna = await bucket.library("Anna")
    for n in range(3):
        await anna.photo(picture(n), f"{n}.jpg")
    await bucket.back_up()
    await bucket.recover(out)
    rows = bucket.tables["assets"]
    rows[0]["trashed_at"] = rows[1]["trashed_at"] = "2024-09-01 00:00:00+00"
    rows[1]["purge_requested_at"] = "2024-09-02 00:00:00+00"
    await bucket.back_up()
    summary = await bucket.recover(out)
    assert summary.complete and summary.trashed == 0
    assert len(files(out)) == 3  # nothing is taken away
    manifest = json.loads((out / "Anna/openphotos-export.json").read_text("utf-8"))
    assert [p["path"] for p in manifest["photos"]] == ["photos/2024-07/2.jpg"]


async def test_a_header_and_a_key_that_are_lost_in_the_bucket(bucket: Bucket, out: Path) -> None:
    """The backup has a second copy of both."""
    anna = await bucket.library("Anna")
    bucket.store.damage(await anna.photo(picture(1), "one.jpg"), 70)
    bucket.store.remove(f"keys/lib/{anna.id}/v1.{bucket.master.key_id_hex}.json")
    await bucket.back_up()
    summary = await bucket.recover(out)
    assert summary.complete and list(files(out).values()) == [picture(1)]


# --- Without one ----------------------------------------------------------------------------------


async def test_without_a_backup_the_files_are_there(bucket: Bucket, out: Path) -> None:
    anna, bo = await bucket.library("Anna"), await bucket.library("Bo")
    await anna.photo(picture(1), "a.jpg")
    await anna.photo(b"\x89PNG\r\n\x1a\n" + bytes(50), "b.png")
    await bo.photo(b"no known format", "c.xyz")
    bucket.store.damage(await bo.photo(picture(2), "d.jpg"), 2000)
    summary = await bucket.recover(out)
    assert not summary.complete and (summary.recovered, summary.problems) == (3, 1)
    names = files(out)
    folders = {n.split("/")[0] for n in names}
    assert folders == {f"library {str(x.id)[-8:]}" for x in (anna, bo)}
    assert sorted(n.rsplit(".")[-1] for n in names) == ["bin", "jpg", "png"]
    text = report(out)
    assert "there is no database backup in the bucket" in text
    assert "nobody can tell if files are missing" in text
    assert "a file without a known name, uploaded" in text


async def test_a_lost_marker_does_not_matter(bucket: Bucket, out: Path) -> None:
    await (await bucket.library("Anna")).photo(picture(1), "a.jpg")
    bucket.store.remove("meta/instance.json")
    assert (await bucket.recover(out)).recovered == 1


# --- Stopping and going on ------------------------------------------------------------------------


async def test_goes_on_where_it_stopped(bucket: Bucket, out: Path) -> None:
    anna = await bucket.library("Anna")
    for n in range(12):
        await anna.photo(picture(n), f"{n}.jpg")
    await bucket.back_up()
    bucket.store.offline_after = 5
    with pytest.raises(Stop, match="run the same command again") as stopped:
        await bucket.recover(out)
    assert stopped.value.code == "connection_lost"
    assert len(files(out)) == 5
    assert not (out / ".openphotos-recover/partial").exists()

    bucket.store.offline, bucket.store.offline_after = False, None
    # The computer went off while a line was written, and one file was lost since.
    with (out / ".openphotos-recover/done.jsonl").open("ab") as log:
        log.write(b'{"object": "0193')
    lost = next(iter(files(out)))
    (out / lost).unlink()
    summary = await bucket.recover(out)
    assert (summary.recovered, summary.earlier) == (12, 4)
    assert len(bucket.store.reads) == 5 + 8
    assert files(out) == {f"Anna/photos/2024-07/{n}.jpg": picture(n) for n in range(12)}


async def test_a_file_that_was_moved_but_not_noted_is_not_doubled(
    bucket: Bucket, out: Path
) -> None:
    await (await bucket.library("Anna")).photo(picture(1), "a.jpg")
    await bucket.back_up()
    await bucket.recover(out)
    log = out / ".openphotos-recover/done.jsonl"
    folder = next(line for line in log.read_text("utf-8").splitlines() if "folder" in line)
    log.write_text(folder + "\n", "utf-8")
    await bucket.recover(out)
    assert list(files(out)) == ["Anna/photos/2024-07/a.jpg"]


async def test_the_same_file_twice_at_the_same_time(bucket: Bucket, out: Path) -> None:
    anna = await bucket.library("Anna")
    for _ in range(6):
        await anna.photo(picture(1), "", known=False)
    assert (await bucket.recover(out, jobs=6)).recovered == 1
    assert list(files(out).values()) == [picture(1)]


async def test_a_full_disk(bucket: Bucket, out: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    await (await bucket.library("Anna")).photo(picture(1), "a.jpg")

    def full(_handle: int) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    with monkeypatch.context() as broken:
        broken.setattr("openphotos.recovery.service.os.fsync", full)
        with pytest.raises(Stop, match="Make room") as stopped:
            await bucket.recover(out)
    assert stopped.value.code == "disk_full" and files(out) == {}
    assert (await bucket.recover(out)).complete


async def test_a_broken_connection_continues_in_the_middle_of_a_file(
    bucket: Bucket, out: Path
) -> None:
    data = picture(1, 2_000_000)
    await (await bucket.library("Anna")).photo(data, "big.jpg")
    await bucket.back_up()
    bucket.store.break_after = 300_000
    assert (await bucket.recover(out)).complete
    assert list(files(out).values()) == [data]


# --- What it refuses ------------------------------------------------------------------------------


async def test_the_wrong_kit_or_bucket(bucket: Bucket, out: Path) -> None:
    await (await bucket.library("Anna")).photo(picture(1), "a.jpg")
    _, other = MasterKey.generate()
    with pytest.raises(NoKeys, match="does not belong to this bucket"):
        await bucket.recover(out, kit=other)
    with pytest.raises(NoKeys, match="Check the bucket name"):
        await Bucket().recover(out)


async def test_the_folder(bucket: Bucket, out: Path) -> None:
    with pytest.raises(OutputError, match="Create it first"):
        await bucket.recover(out / "nowhere")
    (out / ".DS_Store").write_bytes(b"")
    await bucket.library("Anna")
    await bucket.recover(out)
    other = out.parent / "holidays"
    other.mkdir()
    (other / "mine.jpg").write_bytes(b"mine")
    with pytest.raises(OutputError, match="not empty"):
        await bucket.recover(other)
    assert everything(other) == {"mine.jpg": b"mine"}


@pytest.mark.parametrize(
    "name", ["../../evil.jpg", "C:\\evil.jpg", "nul.jpg", "a\nb.jpg", "..", ""]
)
async def test_names_cannot_leave_the_folder(bucket: Bucket, out: Path, name: str) -> None:
    library: Library = await bucket.library(f"../{name}")
    await library.photo(picture(1), name)
    await bucket.back_up()
    assert (await bucket.recover(out)).complete
    assert {p.name for p in out.parent.iterdir()} == {"out"}
    (path,) = files(out)
    assert len(path.split("/")) == 4 and "\n" not in path


async def test_the_log_cannot_point_outside(bucket: Bucket, out: Path) -> None:
    await (await bucket.library("Anna")).photo(picture(1), "a.jpg")
    await bucket.back_up()
    outside = out.parent / "outside.jpg"
    outside.write_bytes(b"x")
    (out / ".openphotos-recover").mkdir()
    entry = {"object": str(uuid.uuid4()), "library": "x", "sha256": "y", "bytes": 1}
    lines = [json.dumps(entry | {"path": p}) for p in ("../outside.jpg", str(outside))]
    (out / ".openphotos-recover/done.jsonl").write_text("\n".join(lines), "utf-8")
    summary = await bucket.recover(out)
    assert (summary.earlier, summary.recovered) == (0, 1) and outside.read_bytes() == b"x"


async def test_nothing_can_write_to_the_bucket(bucket: Bucket) -> None:
    store = ReadOnlyStore(bucket.store)
    before = bucket.store.snapshot()
    for call in (
        store.put("o/x", b"1"),
        store.delete(["meta/instance.json"]),
        store.copy("meta/instance.json", "o/x"),
        store.create_multipart("o/x"),
    ):
        with pytest.raises(NotSupported):
            await call
    assert bucket.store.snapshot() == before


# --- The command ----------------------------------------------------------------------------------


async def test_the_command_asks_for_the_kit(
    bucket: Bucket, out: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    await (await bucket.library("Anna")).photo(picture(1), "a.jpg")
    monkeypatch.delenv("OPENPHOTOS_MASTER_KEY", raising=False)
    monkeypatch.delenv("OPENPHOTOS_MASTER_KEY_FILE", raising=False)
    monkeypatch.setattr(cli, "create_store", lambda _settings: bucket.store)
    answers = ["OPK1-WRONG", bucket.kit]
    args = cli.build_parser().parse_args(["recover", "--out", str(out)])
    settings = Settings(storage_provider="s3", storage_s3_bucket="photos")
    done = await cli.dispatch(args, settings, secret_prompt=lambda _text: answers.pop(0))
    said = capsys.readouterr()
    assert done == cli.EXIT_OK
    assert "not a whole recovery kit" in said.out and "RECOVERY-REPORT.txt" in said.out
    assert bucket.kit not in said.out + said.err
    for path, data in everything(out).items():
        assert bucket.kit.encode() not in data, path
    with pytest.raises(Stop, match="No bucket is set"):
        await cli.dispatch(args, Settings())


@pytest.mark.parametrize("trouble", [GetPassWarning("no terminal"), EOFError()])
async def test_the_kit_is_not_read_in_plain_view(
    out: Path, monkeypatch: pytest.MonkeyPatch, trouble: BaseException
) -> None:
    monkeypatch.delenv("OPENPHOTOS_MASTER_KEY", raising=False)
    monkeypatch.delenv("OPENPHOTOS_MASTER_KEY_FILE", raising=False)

    def prompt(_text: str) -> str:
        if isinstance(trouble, Warning):
            warnings.warn(trouble, stacklevel=1)
            pytest.fail("the kit would be read with echo")
        raise trouble

    args = cli.build_parser().parse_args(["recover", "--out", str(out)])
    settings = Settings(storage_provider="s3", storage_s3_bucket="photos")
    with pytest.raises(MasterKeyError, match="-it"):
        await cli.dispatch(args, settings, secret_prompt=prompt)


def test_the_kit_has_no_option() -> None:
    for option in ("--kit", "--key", "--master-key"):
        with pytest.raises(SystemExit):
            cli.build_parser().parse_args(["recover", "--out", "x", option, "OPK1-"])


# --- The pieces -----------------------------------------------------------------------------------


async def test_copy_text() -> None:
    text = (
        b'SET x;\nCOPY "My Schema"."uploads" (id, "file_name", n) FROM stdin;\n'
        b"1\ta\\tb\\\\c\\nd\t\\N\n2\t\xc3\xa9\\x\t\n\\.\nCOPY public.t (a) FROM stdin;\n\\.\n"
    )

    async def pieces(size: int):  # noqa: ANN202
        for i in range(0, len(text), size):
            yield text[i : i + size]

    for size in (1, 7, 1000):
        assert [item async for item in dump.tables(pieces(size))] == [
            dump.Table("uploads", ("id", "file_name", "n")),
            ("1", "a\tb\\c\nd", None),
            ("2", "\u00e9x", ""),
            dump.Table("t", ("a",)),
        ]

    async def cut():  # noqa: ANN202
        yield text[:80]

    with pytest.raises(ValueError, match="ends inside|values"):
        _ = [item async for item in dump.tables(cut())]


def test_sizes() -> None:
    assert [size_text(n) for n in (0, 999, 1000, 12_340_000, 5 * 10**12, 5 * 10**15)] == [
        "0 bytes",
        "999 bytes",
        "1.0 KB",
        "12.3 MB",
        "5.0 TB",
        "5000.0 TB",
    ]
    assert service.LOST_AFTER > 1 and callable(summary_lines)
