"""ZIP downloads of an album or a selection: the decrypted originals, streamed.

Other people's files go in without their location unless they chose otherwise, exactly as a
single download (``openphotos.sharing.cleaning``). Taking it out does not change a file's length,
so the archive's size is still known before the first byte. A file whose location cannot be taken
out is left out of the archive and counted (``Planned.left_out``).

What goes in:

* ``album``: every asset of the album that is not in the trash, from any library (a shared
  album's contributors included), and both files of each RAW+JPEG pair.
* ``assets``: the given ids, each of which the user must be able to read (else the whole request
  is 404, like a single media request), plus the RAW (or JPEG) partner of each when readable.

Access is ``can_read_filter`` (``openphotos.media.access``), applied to every file, and checked
again when a download link is used. At most ``OPENPHOTOS_DOWNLOAD_MAX_FILES`` files (413
``too_many_files``); there is no limit on bytes, because nothing is buffered: each original is
read from the bucket, decrypted and verified chunk by chunk (64 KiB) and written straight into
the archive (``openphotos.sharing.zipstream``), so memory stays flat however large the album.
"""

import hashlib
import secrets
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.crypto.keks import Kek
from openphotos.crypto.store import EncryptedStore
from openphotos.db.models import Asset, DownloadLink, Library, StoredObject
from openphotos.ids import uuid7
from openphotos.keys.keyring import Keyring
from openphotos.keys.sql import SqlKeyRepository
from openphotos.library.pairs import album_scope
from openphotos.media import scrub
from openphotos.media.access import can_read_filter
from openphotos.media.delivery import VARIANTS, Target, clean_download_name
from openphotos.sharing.cleaning import Decision
from openphotos.sharing.zipstream import ZipEntry


class DownloadError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Planned:
    entries: list[ZipEntry]  # ``ref`` is the file's ``Target``
    keks: dict[tuple[uuid.UUID, int], Kek]
    left_out: int = 0  # files whose location cannot be removed, so they are not sent


def _readable(user_id: uuid.UUID):
    """Live assets the user may read: never the trash (not even the owner's own trashed files,
    which the Trash page shows one by one) and never anything marked for purge."""
    return (
        select(Asset)
        .join(Library, Library.id == Asset.library_id)
        .where(
            can_read_filter(user_id),
            Asset.trashed_at.is_(None),
            Asset.purge_requested_at.is_(None),
        )
    )


async def album_assets(db: AsyncSession, user_id: uuid.UUID, album_id: uuid.UUID) -> list[Asset]:
    """The album's live assets the user may read (the caller checked the album is visible)."""
    rows = await db.scalars(
        _readable(user_id).where(album_scope(album_id)).order_by(Asset.taken_at_sort, Asset.id)
    )
    return list(rows)


async def selected_assets(
    db: AsyncSession, user_id: uuid.UUID, asset_ids: Sequence[uuid.UUID]
) -> list[Asset] | None:
    """The given assets and their pair partners; None if any id is not readable."""
    wanted = list(dict.fromkeys(asset_ids))
    found = list(await db.scalars(_readable(user_id).where(Asset.id.in_(wanted))))
    if len(found) != len(wanted):
        return None
    have = {a.id for a in found}
    partners = [a.paired_with for a in found if a.paired_with and a.paired_with not in have]
    if partners:
        found += list(await db.scalars(_readable(user_id).where(Asset.id.in_(partners))))
    found.sort(key=lambda a: (a.taken_at_sort, a.id))
    return found


def unique_names(names: Sequence[str]) -> list[str]:
    """Safe, unique file names (case-insensitively, for Windows and macOS): a repeat becomes
    ``name (2).ext``, ``name (3).ext`` and so on."""
    seen: set[str] = set()
    out: list[str] = []
    for raw in names:
        name = clean_download_name(raw, "file")
        stem, dot, ext = name.rpartition(".")
        if not dot or not stem:
            stem, ext = name, ""
        candidate, n = name, 1
        while candidate.lower() in seen:
            n += 1
            candidate = f"{stem} ({n}).{ext}" if ext else f"{stem} ({n})"
        seen.add(candidate.lower())
        out.append(candidate)
    return out


async def plan(
    db: AsyncSession, keyring: Keyring, assets: Sequence[Asset], *, max_files: int
) -> Planned:
    """The archive's entries (one per original) and the library keys to decrypt them."""
    if len(assets) > max_files:
        raise DownloadError(
            413, "too_many_files", f"A download can hold at most {max_files} files."
        )
    ids = [a.id for a in assets]
    originals: dict[uuid.UUID, StoredObject] = {}
    if ids:
        rows = await db.scalars(
            select(StoredObject)
            .where(StoredObject.asset_id.in_(ids), StoredObject.role == "original")
            .order_by(StoredObject.created_at, StoredObject.id)
        )
        for row in rows:
            if row.asset_id is not None:
                originals[row.asset_id] = row  # later rows win (re-keyed copies)
    present = [a for a in assets if a.id in originals]
    names = unique_names([a.file_name for a in present])
    entries: list[ZipEntry] = []
    keks: dict[tuple[uuid.UUID, int], Kek] = {}
    repo = SqlKeyRepository(db)
    for asset, name in zip(present, names, strict=True):
        stored = originals[asset.id]
        target = Target(
            asset_id=asset.id,
            library_id=asset.library_id,
            object_id=stored.id,
            key=stored.key,
            role=stored.role,
            header=bytes(stored.crypto_header),
            plaintext_bytes=stored.plaintext_bytes,
            key_version=stored.library_key_version,
            variant=VARIANTS["original"],
            mime=asset.mime,
            file_name=asset.file_name,
        )
        pair = (asset.library_id, stored.library_key_version)
        if pair not in keks:
            keks[pair] = await keyring.library_kek(repo, *pair)
        modified = asset.taken_at_local or asset.uploaded_at.astimezone(UTC).replace(tzinfo=None)
        entries.append(
            ZipEntry(name=name, size=stored.plaintext_bytes, modified=modified, ref=target)
        )
    return Planned(entries=entries, keks=keks)


def apply_decision(planned: Planned, decision: Decision) -> Planned:
    """The archive as this reader may have it."""
    entries: list[ZipEntry] = []
    for entry in planned.entries:
        target = entry.ref
        assert isinstance(target, Target)  # noqa: S101 - set by plan()
        if target.asset_id in decision.refused:
            continue
        patches = decision.patches.get(target.asset_id)
        entries.append(replace(entry, ref=replace(target, patches=patches)) if patches else entry)
    return replace(planned, entries=entries, left_out=len(planned.entries) - len(entries))


def opener(estore: EncryptedStore, keks: dict[tuple[uuid.UUID, int], Kek]):
    async def open_entry(entry: ZipEntry) -> AsyncIterator[bytes]:
        target = entry.ref
        assert isinstance(target, Target)  # noqa: S101 - set by plan()
        stream = await estore.get(
            target.key,
            kek=keks[(target.library_id, target.key_version)],
            expect=target.expect,
            header=target.header,
            plaintext_bytes=target.plaintext_bytes,
        )
        if target.patches is None:
            return stream
        return scrub.apply(stream, scrub.decode(target.patches))

    return open_entry


# --- Download links ---------------------------------------------------------------------------


def _hash(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8")).digest()


async def create_link(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    album_id: uuid.UUID | None,
    asset_ids: Sequence[uuid.UUID] | None,
    ttl_seconds: int,
) -> tuple[str, datetime]:
    """A random token (only its hash is stored) for ``GET /api/downloads/{token}``."""
    now = datetime.now(UTC)
    await db.execute(delete(DownloadLink).where(DownloadLink.expires_at < now))
    token = secrets.token_urlsafe(32)
    expires = now + timedelta(seconds=ttl_seconds)
    db.add(
        DownloadLink(
            id=uuid7(),
            token_hash=_hash(token),
            user_id=user_id,
            album_id=album_id,
            asset_ids=list(asset_ids) if asset_ids is not None else None,
            expires_at=expires,
        )
    )
    await db.flush()
    return token, expires


async def find_link(db: AsyncSession, *, user_id: uuid.UUID, token: str) -> DownloadLink | None:
    """The user's unexpired link for ``token``. Usable more than once until it expires (a
    browser or download manager may retry); it is worthless without that user's session."""
    if not 16 <= len(token) <= 128:
        return None
    return await db.scalar(
        select(DownloadLink).where(
            DownloadLink.token_hash == _hash(token),
            DownloadLink.user_id == user_id,
            DownloadLink.expires_at > datetime.now(UTC),
        )
    )
