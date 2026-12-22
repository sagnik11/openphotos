"""``openphotos recover`` on a bucket as a real server leaves it (OP-065): uploads through the API,
the worker's metadata stage and its daily backup, on real Postgres with the real ``pg_dump`` and
``pg_restore``. Then the server and the database are gone."""

import asyncio
import hashlib
import json
import os
import subprocess
import sys
import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from guidekit import RealBucket, documented, s3_values, with_image
from mediakit import full_exif, jpeg, moov, mp4
from rawkit import make_nef
from sitekit import PART, Site

from openphotos import cli
from openphotos.backups.pg import PgTools
from openphotos.db.models import Asset
from openphotos.export.service import Labels, build
from openphotos.jobs.stages import STAGE_BACKUP, STAGE_METADATA

pytestmark = pytest.mark.anyio

TAKEN = "2024:06:01 12:30:45"


def shot(taken: str, scan: int) -> bytes:
    return jpeg(full_exif(original=taken, offset="+02:00"), scan=bytes([scan]) * 5000)


PAIR_JPEG = shot(TAKEN, 1)
PAIR_RAW = make_nef(shot(TAKEN, 2), taken=TAKEN, pad=3 * PART)
VIDEO = mp4(
    moov(datetime(2023, 7, 2, 10, 0, tzinfo=UTC), apple=None), moov_at_end=True, mdat_size=5 * PART
)
TRASHED, ROTATED, MEMBERS = (shot("2022:01:05 08:00:00", n) for n in (3, 4, 5))
DAMAGED, MISSING, DELETED = (shot("2021:11:30 20:00:00", n) for n in (6, 7, 8))
LATE = shot("2024:08:09 09:09:09", 9)


@dataclass(frozen=True)
class People:
    owner: str  # the folder of each
    member: str
    exported: dict[str, bytes]  # the sidecars and albums of the owner's export


async def key_of(site: Site, who: str, data: bytes) -> tuple[str, str]:
    """The asset id and the bucket key of an uploaded file."""
    library = await site.library(who)
    async with site.apps[0].state.sessionmaker() as db:
        found = await db.execute(
            sa.text(
                "SELECT a.id, s.key FROM assets a JOIN stored_objects s ON s.asset_id = a.id "
                "WHERE s.role = 'original' AND a.library_id = :l AND a.sha256 = :h"
            ),
            {"l": library, "h": hashlib.sha256(data).hexdigest()},
        )
        asset, key = found.one()
        return str(asset), key


async def ok(site: Site, method: str, path: str, who: str, **kw: object) -> None:
    answer = await site.call(method, path, who, **kw)
    assert answer.status_code in (200, 201, 202), answer.text


async def lived_in(site: Site) -> People:
    """Two people's photos, a backup, one more photo; then something happens to the bucket."""
    await site.wizard()
    owner, member = site.owner, site.seed.session(site.seed.user("member"))
    await site.upload(owner, PAIR_JPEG, name="DSC_7.JPG")
    await site.upload(owner, PAIR_RAW, name="DSC_7.NEF", mime="image/x-nikon-nef")
    await site.upload(owner, VIDEO, name="Müller's clip.mp4", mime="video/mp4")
    await site.upload(owner, TRASHED, name="blurred.jpg")
    await site.upload(owner, DAMAGED, name="damaged.jpg")
    await site.upload(owner, DELETED, name="deleted.jpg")
    library = await site.library(owner)
    async with site.apps[0].state.sessionmaker() as db:
        for name, whose in (("Sam", library), ("Kim", await site.library(member))):
            await db.execute(
                sa.text(
                    "UPDATE users SET display_name = :n "
                    "WHERE id = (SELECT owner_id FROM libraries WHERE id = :l)"
                ),
                {"n": name, "l": whose},
            )
        await db.commit()
    await ok(site, "POST", f"/api/admin/keys/libraries/{library}/rotate", owner)
    await site.upload(owner, ROTATED, name="after rotation.jpg")
    await site.upload(member, MEMBERS, name="member.jpg")
    await site.upload(member, PAIR_JPEG, name="DSC_7.JPG")  # both have this one
    await site.upload(member, MISSING, name="missing.jpg")
    assert await site.work(STAGE_METADATA) == 10

    ids = {data: (await key_of(site, owner, data))[0] for data in (PAIR_JPEG, VIDEO)}
    album = {"name": "Summer 6/24", "assetIds": list(ids.values())}
    await ok(site, "POST", "/api/albums", owner, json=album)
    for data in (TRASHED, DELETED):
        asset, _ = await key_of(site, owner, data)
        await ok(site, "POST", "/api/assets/trash", owner, json={"assetIds": [asset]})
    await ok(site, "POST", "/api/trash/purge", owner, json={"assetIds": [asset]})
    await site.run_periodic(STAGE_BACKUP, after=timedelta(0))
    exported = await export(site, library)
    await site.upload(owner, LATE, name="late.jpg")

    _, damaged = await key_of(site, owner, DAMAGED)
    whole = bytearray(site.bucket.data(damaged))
    whole[-100] ^= 1
    await site.bucket.put(damaged, bytes(whole))
    _, missing = await key_of(site, member, MISSING)
    await site.bucket.delete([missing])
    return People("Sam", "Kim", exported)


async def export(site: Site, library: uuid.UUID) -> dict[str, bytes]:
    """What an export of the whole library writes next to the photos."""
    state = site.apps[0].state
    async with state.sessionmaker() as db:
        ids = list(await db.scalars(sa.select(Asset.id).where(Asset.library_id == library)))
        labels = Labels(uuid.uuid4(), datetime.now(UTC).date(), part=1, parts=1, library=True)
        archive = await build(db, state.keyring, library, ids, labels)
    entries = {e.name.split("/", 1)[1]: e.ref for e in archive.planned.entries}
    return {
        name: data
        for name, data in entries.items()
        if isinstance(data, bytes) and name.startswith(("photos/", "albums/"))
    }


def recovered(out: Path) -> dict[str, bytes]:
    return {
        path.relative_to(out).as_posix(): path.read_bytes()
        for path in out.rglob("*")
        if path.is_file()
        and ".openphotos-recover" not in path.parts
        and path.suffix not in (".json", ".xmp", ".txt")
    }


def short(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:8]


def check_with_backup(out: Path, people: People) -> None:
    files = recovered(out)
    (late,) = [name for name, data in files.items() if data == LATE]
    assert late.startswith(f"{people.owner}/photos/2024-08/") and late.endswith(".jpg")
    del files[late]
    expected = {
        f"{people.owner}/photos/2024-06/DSC_7.JPG": PAIR_JPEG,
        f"{people.owner}/photos/2024-06/DSC_7.NEF": PAIR_RAW,
        f"{people.owner}/photos/2023-07/Müller's clip.mp4": VIDEO,
        f"{people.owner}/photos/2022-01/after rotation.jpg": ROTATED,
        f"{people.owner}/trash/2022-01/blurred.jpg": TRASHED,
        f"{people.member}/photos/2022-01/member.jpg": MEMBERS,
        f"{people.member}/photos/2024-06/DSC_7.JPG": PAIR_JPEG,
    }
    assert {n: short(d) for n, d in files.items()} == {n: short(d) for n, d in expected.items()}
    about = json.loads((out / people.owner / "photos/2024-06/DSC_7.JPG.json").read_text("utf-8"))
    assert about["sha256"] == hashlib.sha256(PAIR_JPEG).hexdigest()
    assert about["takenAt"]["local"].startswith("2024-06-01T12:30:45")
    assert (about["camera"]["make"], about["camera"]["model"]) == ("Nikon", "D850")
    assert [a["name"] for a in about["albums"]] == ["Summer 6/24"]
    pair = json.loads((out / people.owner / "photos/2024-06/DSC_7.NEF.json").read_text("utf-8"))
    assert about["pairedWith"] == {"fileName": "DSC_7.NEF", "sha256": pair["sha256"]}
    assert pair["pairedWith"] == {"fileName": "DSC_7.JPG", "sha256": about["sha256"]}
    (album,) = (out / people.owner / "albums").iterdir()
    assert len(json.loads(album.read_text("utf-8"))["photos"]) == 2
    # The same sidecars and albums, to the byte, as an export has: an import reads both.
    mine = out / people.owner
    written = {
        path.relative_to(mine).as_posix(): path.read_bytes()
        for path in [*mine.glob("photos/*/*"), *mine.glob("albums/*")]
        if path.suffix in (".json", ".xmp")
    }
    damaged = {f"photos/2021-11/damaged.jpg{ending}" for ending in (".json", ".xmp")}
    assert people.exported.keys() - written.keys() == damaged
    for name, data in written.items():
        assert data.decode() == people.exported[name].decode(), name
    report = (out / "RECOVERY-REPORT.txt").read_text("utf-8")
    assert "come from the database backup of" in report
    assert "NOT RECOVERED: 2 files" in report
    assert f"damaged.jpg, taken 2021-11-30, of {people.owner}: it is damaged" in report
    assert f"missing.jpg, taken 2021-11-30, of {people.member}: it is not in the bucket" in report
    assert "deleted.jpg" not in report


async def test_names_dates_and_albums_with_the_backup(
    site: Site, pg_tools: PgTools, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    people = await lived_in(site)
    out, kit = tmp_path / "out", tmp_path / "kit"
    out.mkdir()
    kit.write_text(site.kit + "\n")
    kit.chmod(0o600)
    before = {key: site.bucket.data(key) for key in site.bucket.names()}
    monkeypatch.setattr(cli, "create_store", lambda _settings: site.bucket)
    lost = site.settings.model_copy(
        update={
            "database_url": "postgresql+psycopg://gone.invalid/x",
            "storage_provider": "s3",
            "storage_s3_bucket": "photos",
        }
    )
    args = cli.build_parser().parse_args(["recover", "--out", str(out), "--key-file", str(kit)])
    assert await cli.dispatch(args, lost) == cli.EXIT_INCOMPLETE
    check_with_backup(out, people)
    first = recovered(out)
    assert await cli.dispatch(args, lost) == cli.EXIT_INCOMPLETE  # again: the same, and no copies
    assert recovered(out) == first

    # Without the backup: the same files, without their names.
    plain = tmp_path / "plain"
    plain.mkdir()
    await site.bucket.delete(site.bucket.names("backups/"))
    args = cli.build_parser().parse_args(["recover", "--out", str(plain), "--key-file", str(kit)])
    assert await cli.dispatch(args, lost) == cli.EXIT_INCOMPLETE  # the damaged one
    files = recovered(plain)
    owners = [PAIR_JPEG, PAIR_RAW, VIDEO, TRASHED, ROTATED, DELETED, LATE]
    everyone = [*owners, MEMBERS, PAIR_JPEG]
    assert Counter(map(short, files.values())) == Counter(map(short, everyone))
    for name, data in files.items():
        assert hashlib.sha256(data).hexdigest().startswith(name.rsplit("/", 1)[1].split(".")[0])
    months = {data: name.split("/")[2] for name, data in files.items()}
    assert (months[PAIR_JPEG], months[TRASHED], months[VIDEO]) == ("2024-06", "2022-01", "2023-07")
    endings = {data: name.rsplit(".")[-1] for name, data in files.items()}
    assert (endings[PAIR_JPEG], endings[VIDEO], endings[PAIR_RAW]) == ("jpg", "mp4", "nef")
    report = (plain / "RECOVERY-REPORT.txt").read_text("utf-8")
    assert "there is no database backup in the bucket" in report
    assert "NOT RECOVERED: 1 file." in report

    after = {key: site.bucket.data(key) for key in site.bucket.names()}
    assert after == {k: data for k, data in before.items() if not k.startswith("backups/")}


def typed(command: str, folder: Path, answer: str) -> tuple[int, str]:
    """Runs a command of the guide in a terminal, and types ``answer`` when it asks."""
    if sys.platform == "win32":
        raise RuntimeError("needs a Unix terminal")
    import pty

    ours, its = pty.openpty()
    proc = subprocess.Popen(  # noqa: S603 - the guide's own commands
        ["bash", "-c", command],  # noqa: S607
        cwd=folder,
        stdin=its,
        stdout=its,
        stderr=its,
        start_new_session=True,
    )
    os.close(its)
    shown = b""
    asked = False
    while True:
        try:
            piece = os.read(ours, 4096)
        except OSError:  # the terminal is closed: it has ended
            break
        if not piece:
            break
        shown += piece
        if not asked and b"hidden as you type): " in shown:
            asked = True
            os.write(ours, answer.encode() + b"\n")
    os.close(ours)
    return proc.wait(timeout=60), shown.decode("utf-8", "replace")


@pytest.mark.skipif(
    "OPENPHOTOS_TEST_IMAGE" not in os.environ, reason="needs the server image and an S3 server"
)
async def test_the_recovery_in_the_guide(site: Site, pg_tools: PgTools, tmp_path: Path) -> None:
    people = await lived_in(site)
    bucket = RealBucket(site.bucket, f"recover-{uuid.uuid4().hex[:12]}")
    await asyncio.to_thread(bucket.fill)
    before = await asyncio.to_thread(bucket.etags)
    env, (make_folder, anywhere, linux) = documented(
        "23. Get your files back without the site", s3_values(bucket.name)
    )
    for command, mode in ((linux, 0o700), (anywhere, 0o777)):
        folder = tmp_path / f"computer-{mode:o}"
        folder.mkdir()
        (folder / "recover.env").write_text(env)
        subprocess.run(["bash", "-c", make_folder], cwd=folder, check=True)  # noqa: S603, S607, ASYNC221
        # Docker Desktop lets any user of a container write to a folder. Docker on Linux does not.
        (folder / "recovered").chmod(mode)
        code, shown = await asyncio.to_thread(typed, with_image(command), folder, site.kit)
        assert code == cli.EXIT_INCOMPLETE, shown
        assert "damaged.jpg" not in shown and "NOT RECOVERED: 2 files" in shown
        check_with_backup(folder / "recovered", people)
        secrets = [site.kit, os.environ["OPENPHOTOS_TEST_S3_SECRET_KEY"]]
        assert not any(secret in shown for secret in secrets)
        for path in (folder / "recovered").rglob("*"):
            if path.is_file():
                content = path.read_bytes()
                assert not any(secret.encode() in content for secret in secrets), path
        code, shown = await asyncio.to_thread(typed, with_image(command), folder, site.kit)
        assert code == cli.EXIT_INCOMPLETE and "by an earlier run" in shown
        check_with_backup(folder / "recovered", people)
    assert await asyncio.to_thread(bucket.etags) == before
