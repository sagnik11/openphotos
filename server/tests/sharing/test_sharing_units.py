"""Album sharing without a database: the ZIP writer, file names, the invite link contract, the
mail, the album routing of the event hub and the new settings."""

import asyncio
import hashlib
import io
import os
import shutil
import subprocess
import sys
import uuid
import zipfile
from collections.abc import AsyncIterator
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr, ValidationError

from openphotos.config import Settings
from openphotos.library.events import AlbumEvent, ChangeHub
from openphotos.sharing import invites, mail
from openphotos.sharing.downloads import unique_names
from openphotos.sharing.zipstream import MAX32, ZipEntry, ZipSizeError, archive_size, stream_zip

WHEN = datetime(2024, 5, 1, 9, 3, 7)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def entries(files: dict[str, bytes]) -> list[ZipEntry]:
    return [ZipEntry(name, len(data), WHEN, ref=data) for name, data in files.items()]


async def chunks_of(entry: ZipEntry) -> AsyncIterator[bytes]:
    data = entry.ref
    assert isinstance(data, bytes)

    async def gen() -> AsyncIterator[bytes]:
        for i in range(0, len(data), 65536):
            yield data[i : i + 65536]

    return gen()


async def build(files: dict[str, bytes], *, force_zip64: bool = False) -> bytes:
    es = entries(files)
    out = b"".join([c async for c in stream_zip(es, chunks_of, force_zip64=force_zip64)])
    assert len(out) == archive_size(es, force_zip64=force_zip64)
    return out


FILES = {
    "IMG_0001.jpg": os.urandom(200_000),
    "Ürlaub/Straße.CR3": b"raw" * 5,
    "empty.txt": b"",
}


@pytest.mark.anyio
@pytest.mark.parametrize("force_zip64", [False, True])
async def test_zip_round_trip(force_zip64: bool) -> None:
    archive = zipfile.ZipFile(io.BytesIO(await build(FILES, force_zip64=force_zip64)))
    assert archive.testzip() is None
    assert archive.namelist() == list(FILES)
    for info in archive.infolist():
        assert info.compress_type == zipfile.ZIP_STORED
        assert info.flag_bits & 0x0808 == 0x0808  # data descriptor, UTF-8 name
        assert info.date_time == (2024, 5, 1, 9, 3, 6)  # DOS time has 2-second steps
        assert archive.read(info) == FILES[info.filename]


@pytest.mark.anyio
async def test_empty_archive_and_old_dates() -> None:
    archive = zipfile.ZipFile(io.BytesIO(await build({})))
    assert archive.namelist() == []
    old = [ZipEntry("old.jpg", 1, datetime(1975, 1, 1), ref=b"x")]
    data = b"".join([c async for c in stream_zip(old, chunks_of)])
    assert zipfile.ZipFile(io.BytesIO(data)).infolist()[0].date_time == (1980, 1, 1, 0, 0, 0)


@pytest.mark.anyio
@pytest.mark.parametrize("announced", [3, 5])
async def test_a_file_of_the_wrong_size_stops_the_stream(announced: int) -> None:
    bad = [ZipEntry("a", announced, WHEN, ref=b"four")]
    with pytest.raises(ZipSizeError):
        async for _ in stream_zip(bad, chunks_of):
            pass


UNZIP = shutil.which("unzip")


@pytest.mark.skipif(UNZIP is None, reason="Info-ZIP unzip is not installed")
def test_info_zip_accepts_the_archive(tmp_path: Path) -> None:
    assert UNZIP is not None
    for force in (False, True):
        path = tmp_path / f"a{force}.zip"
        path.write_bytes(asyncio.run(build(FILES, force_zip64=force)))
        result = subprocess.run(
            [UNZIP, "-t", str(path)], capture_output=True, text=True, check=False
        )
        assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.anyio
@pytest.mark.skipif(sys.platform != "linux", reason="needs a sparse file (Linux)")
async def test_an_entry_over_4_gib(tmp_path: Path) -> None:
    """A 4 GiB + 1 KiB file followed by a small one: ZIP64 sizes, an offset past 4 GiB, and the
    ZIP64 end records. The big file's bytes are zeros, written as a hole in a sparse file."""
    big = MAX32 + 1024
    zeros = bytes(16 * 1024 * 1024)

    async def opener(entry: ZipEntry) -> AsyncIterator[bytes]:
        async def gen() -> AsyncIterator[bytes]:
            if entry.ref == "big":
                left = big
                while left:
                    n = min(left, len(zeros))
                    yield zeros if n == len(zeros) else zeros[:n]
                    left -= n
            else:
                yield b"tail"

        return gen()

    es = [ZipEntry("big.raw", big, WHEN, ref="big"), ZipEntry("after.txt", 4, WHEN, ref="small")]
    path = tmp_path / "big.zip"
    with path.open("wb") as f:
        async for chunk in stream_zip(es, opener):
            if chunk is zeros or (len(chunk) > 1024 and not any(chunk[:64])):
                f.seek(len(chunk), os.SEEK_CUR)  # a hole reads back as zeros
            else:
                f.write(chunk)
        f.truncate()
    assert path.stat().st_size == archive_size(es)
    archive = zipfile.ZipFile(path)
    infos = {i.filename: i for i in archive.infolist()}
    assert infos["big.raw"].file_size == big
    assert infos["after.txt"].header_offset > MAX32
    assert archive.read("after.txt") == b"tail"


def test_unique_names() -> None:
    names = ["IMG_1.JPG", "img_1.jpg", "IMG_1.JPG", "a/b.jpg", "", "noext", "NOEXT", ".hidden"]
    assert unique_names(names) == [
        "IMG_1.JPG",
        "img_1 (2).jpg",
        "IMG_1 (3).JPG",
        "a_b.jpg",
        "file",
        "noext",
        "NOEXT (2)",
        "hidden",
    ]


def test_invite_token_matches_the_auth_service_contract() -> None:
    token = invites.new_token()
    assert len(token) == 43 and token.isascii()
    assert set(token) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")
    assert invites.hash_token(token) == hashlib.sha256(token.encode()).digest()
    assert invites.invite_link("https://p.example", token) == f"https://p.example/invite#{token}"


def test_public_url_must_be_an_origin() -> None:
    assert Settings(public_url="https://photos.example.com/").public_url == (
        "https://photos.example.com"
    )
    for bad in ("photos.example.com", "https://photos.example.com/app", "ftp://x"):
        with pytest.raises(ValidationError):
            Settings(public_url=bad)
    assert not Settings().smtp_enabled
    assert Settings(smtp_host="smtp.example", smtp_from="a@example").smtp_enabled


def test_mail_text() -> None:
    settings = Settings(public_url="https://photos.example", smtp_from="photos@example")
    album_id = uuid.uuid4()
    invite = mail.compose(
        settings=settings, to="maya@example", sharer="Alice", album="Goa", album_id=album_id,
        invite_url="https://photos.example/invite#tok",
    )  # fmt: skip
    assert invite["Subject"] == "Alice shared the album Goa with you"
    assert invite["To"] == "maya@example" and invite["From"] == "photos@example"
    body = invite.get_content()
    assert body.startswith("Alice shared the album Goa with you: https://photos.example/invite#tok")
    plain = mail.compose(
        settings=settings, to="bob@example", sharer="Alice", album="Goa", album_id=album_id,
        invite_url=None,
    )  # fmt: skip
    assert plain.get_content().strip() == (
        f"Alice shared the album Goa with you: https://photos.example/albums/{album_id}"
    )
    assert plain.get_content_type() == "text/plain"


class FakeSMTP:
    instances: list["FakeSMTP"] = []

    def __init__(self, host: str, port: int, timeout: float, **kwargs: Any) -> None:
        self.calls: list[tuple[str, Any]] = [("connect", (host, port, "ssl" in kwargs))]
        FakeSMTP.instances.append(self)

    def __enter__(self) -> "FakeSMTP":
        return self

    def __exit__(self, *exc: object) -> None:
        self.calls.append(("quit", None))

    def starttls(self, context: object) -> None:
        self.calls.append(("starttls", None))

    def login(self, user: str, password: str) -> None:
        self.calls.append(("login", (user, password)))

    def send_message(self, msg: object) -> None:
        self.calls.append(("send", None))


class FakeSMTPSSL(FakeSMTP):
    def __init__(self, host: str, port: int, timeout: float, context: object) -> None:
        super().__init__(host, port, timeout, ssl=True)


def test_smtp_delivery_modes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mail.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(mail.smtplib, "SMTP_SSL", FakeSMTPSSL)
    msg = mail.compose(
        settings=Settings(smtp_from="a@example"), to="b@example", sharer="A", album="X",
        album_id=uuid.uuid4(), invite_url=None,
    )  # fmt: skip
    FakeSMTP.instances.clear()
    mail.send_message(
        Settings(
            smtp_host="mx", smtp_from="a@example", smtp_user="u", smtp_password=SecretStr("p")
        ),
        msg,
    )
    mail.send_message(Settings(smtp_host="mx", smtp_port=465, smtp_from="a@example"), msg)
    mail.send_message(
        Settings(smtp_host="mx", smtp_port=25, smtp_starttls=False, smtp_from="a@example"), msg
    )
    steps = [[name for name, _ in i.calls] for i in FakeSMTP.instances]
    assert steps == [
        ["connect", "starttls", "login", "send", "quit"],
        ["connect", "send", "quit"],
        ["connect", "send", "quit"],
    ]
    assert FakeSMTP.instances[1].calls[0][1] == ("mx", 465, True)


@pytest.mark.anyio
async def test_no_mail_is_queued_without_smtp() -> None:
    sent = await mail.queue_share_email(
        None,  # type: ignore[arg-type]  # not touched when SMTP is off
        Settings(),
        share=None,  # type: ignore[arg-type]
        invite_token=None,
    )
    assert sent is False


def _album_payload(**fields: object) -> str:
    import json

    base: dict[str, object] = {
        "album": str(ALBUM),
        "library": str(OWNER_LIB),
        "entity": "asset",
        "id": str(uuid.uuid4()),
        "op": "upsert",
        "user": None,
        "foreign": False,
    }
    base.update({k: str(v) if isinstance(v, uuid.UUID) else v for k, v in fields.items()})
    return json.dumps(base)


ALBUM = uuid.uuid4()
OWNER_LIB = uuid.uuid4()
RECIPIENT = uuid.uuid4()
RECIPIENT_LIB = uuid.uuid4()


@pytest.mark.anyio
async def test_hub_routes_album_events_by_share() -> None:
    hub = ChangeHub("postgresql://invalid.invalid/none", reconnect_delay=60)
    try:
        async with (
            hub.subscribe(OWNER_LIB) as owner,
            hub.subscribe(RECIPIENT_LIB, user_id=RECIPIENT) as recipient,
            hub.subscribe(uuid.uuid4(), user_id=uuid.uuid4()) as stranger,
        ):
            # Not watched yet: nothing for the recipient; the owner ignores own-library assets.
            hub.dispatch_album(_album_payload())
            assert recipient.queue.empty() and owner.queue.empty()
            # The share starts the watch at once and reaches both sides.
            hub.dispatch_album(_album_payload(entity="share", user=RECIPIENT))
            assert ALBUM in recipient.albums
            assert owner.queue.qsize() == 1 and recipient.queue.qsize() == 1
            hub.dispatch_album(_album_payload())
            assert recipient.queue.qsize() == 2 and owner.queue.qsize() == 1
            # A contributor's asset (another library) also reaches the owner.
            hub.dispatch_album(_album_payload(foreign=True))
            assert recipient.queue.qsize() == 3 and owner.queue.qsize() == 2
            # Only the location changed (OP-063): for the one person named, if they see the album.
            hub.dispatch_album(_album_payload(user=uuid.uuid4()))
            assert recipient.queue.qsize() == 3 and owner.queue.qsize() == 2
            hub.dispatch_album(_album_payload(user=RECIPIENT, foreign=True))
            assert recipient.queue.qsize() == 4 and owner.queue.qsize() == 2
            recipient.queue.get_nowait()
            # Revoke: the watch ends; later events do not reach the recipient.
            hub.dispatch_album(_album_payload(entity="share", user=RECIPIENT, op="delete"))
            assert ALBUM not in recipient.albums and recipient.queue.qsize() == 4
            hub.dispatch_album(_album_payload(entity="album", id=ALBUM))
            assert recipient.queue.qsize() == 4
            hub.dispatch_album(_album_payload(user=RECIPIENT))
            assert recipient.queue.qsize() == 4
            hub.dispatch_album("garbage")
            assert stranger.queue.empty()
            items = [recipient.queue.get_nowait() for _ in range(4)]
            assert all(isinstance(i, AlbumEvent) for i in items)
        assert hub._album_subs == {} and hub._user_subs == {}  # noqa: SLF001
    finally:
        await hub.aclose()
    await asyncio.sleep(0)


def test_the_access_rule_never_correlates_with_the_outer_library() -> None:
    """``can_read_filter`` sits in queries over ``assets JOIN libraries``: its album subquery must
    keep its own ``libraries``. Correlating it would turn "owner of the album" into "owner of the
    asset's library"."""
    from sqlalchemy import select
    from sqlalchemy.dialects import postgresql

    from openphotos.db.models import Asset, Library
    from openphotos.media.access import can_read_filter

    query = (
        select(Asset.id)
        .join(Library, Library.id == Asset.library_id)
        .where(can_read_filter(uuid.uuid4()))
    )
    sql = str(query.compile(dialect=postgresql.dialect()))
    assert "FROM albums JOIN libraries ON libraries.id = albums.library_id" in sql
