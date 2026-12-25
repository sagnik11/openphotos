"""Planning an export and putting one part of it together.

**Whose photos.** Only the caller's own library, always: a photo of someone else in the caller's
album is counted and left out, and so is the whole of an album shared with them. Own photos go out
with everything known about them, location included. Files in the trash are not exported.

**Parts.** An export is a range of asset ids. Ids are UUIDv7, so that is the order of upload, which
nothing the user does later can change: a part holds the same photos when it is downloaded again,
whatever was edited, uploaded or deleted in between (a deleted photo is simply gone from it). The
plan only says where each part begins and ends; nothing is stored, and no part depends on another.

**Memory.** The originals are streamed (``openphotos.sharing.zipstream``). What is held for a part
is its rows and sidecars, a few KB per photo; a part has at most ``MAX_PART_FILES`` photos.
"""

import uuid
from collections import defaultdict
from collections.abc import AsyncIterator, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.crypto.store import EncryptedStore
from openphotos.db.models import Album, AlbumAsset, Asset, AssetMetadata, Camera, StoredObject
from openphotos.export import sidecars
from openphotos.export.names import Names, safe_name
from openphotos.export.progress import Problem
from openphotos.keys.keyring import Keyring
from openphotos.library.pairs import album_scope, displayed, in_album
from openphotos.library.people import names_in
from openphotos.library.tags import of_photos as tags_of_photos
from openphotos.media.delivery import Target
from openphotos.ml.photo_text import texts_of
from openphotos.sharing import downloads
from openphotos.sharing.downloads import Planned
from openphotos.sharing.zipstream import ZipEntry

MAX_PART_FILES = 2000
SIDECAR_BYTES = 4096  # what the two sidecars of a photo and its directory entries take, about


# --- What to export ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Scope:
    """Everything, unless one of these is set."""

    album_id: uuid.UUID | None = None
    asset_ids: tuple[uuid.UUID, ...] | None = None

    @property
    def kind(self) -> str:
        if self.album_id is not None:
            return "album"
        return "selection" if self.asset_ids is not None else "library"


def _own(library_id: uuid.UUID) -> tuple[ColumnElement[bool], ...]:
    return (
        Asset.library_id == library_id,
        Asset.trashed_at.is_(None),
        Asset.purge_requested_at.is_(None),
    )


def _within(scope: Scope) -> list[ColumnElement[bool]]:
    """Both files of a RAW+JPEG pair come along when one of them is chosen."""
    if scope.album_id is not None:
        return [in_album(scope.album_id)]
    if scope.asset_ids is not None:
        ids = list(scope.asset_ids)
        return [or_(Asset.id.in_(ids), Asset.paired_with.in_(ids))]
    return []


@dataclass(slots=True)
class Part:
    first: uuid.UUID
    last: uuid.UUID
    files: int
    bytes: int


def split(photos: Iterable[tuple[uuid.UUID, int]], part_bytes: int) -> list[Part]:
    """Parts of about ``part_bytes`` each, in the order given. A file bigger than that is a part
    of its own: a photo is never cut."""
    parts: list[Part] = []
    room = 0
    for ident, size in photos:
        cost = size + SIDECAR_BYTES
        if not parts or cost > room or parts[-1].files >= MAX_PART_FILES:
            parts.append(Part(ident, ident, 0, 0))
            room = part_bytes
        part = parts[-1]
        part.last = ident
        part.files += 1
        part.bytes += size
        room -= cost
    return parts


@dataclass(frozen=True, slots=True)
class Plan:
    parts: list[Part]
    files: int
    bytes: int
    albums: int
    left_out: int  # photos of other people in this album or selection
    missing: int  # own photos whose original is not in the bucket's records


async def plan(db: AsyncSession, library_id: uuid.UUID, scope: Scope, *, part_bytes: int) -> Plan:
    stored = (
        select(StoredObject.id)
        .where(StoredObject.asset_id == Asset.id, StoredObject.role == "original")
        .correlate(Asset)
        .exists()
    )
    rows = await db.execute(
        select(Asset.id, Asset.bytes, stored)
        .where(*_own(library_id), *_within(scope))
        .order_by(Asset.id)
    )
    photos: list[tuple[uuid.UUID, int]] = []
    missing = 0
    for ident, size, there in rows.tuples():
        if there:
            photos.append((ident, size))
        else:
            missing += 1
    parts = split(photos, part_bytes)
    return Plan(
        parts=parts,
        files=len(photos),
        bytes=sum(p.bytes for p in parts),
        albums=await _count_albums(db, library_id, scope),
        left_out=await _count_others(db, library_id, scope),
        missing=missing,
    )


async def _count_albums(db: AsyncSession, library_id: uuid.UUID, scope: Scope) -> int:
    if scope.album_id is not None:
        return 1
    query = select(func.count(Album.id.distinct())).where(Album.library_id == library_id)
    if scope.asset_ids is not None:
        query = query.join(AlbumAsset, AlbumAsset.album_id == Album.id).where(
            AlbumAsset.asset_id.in_(select(Asset.id).where(*_own(library_id), *_within(scope)))
        )
    return int(await db.scalar(query) or 0)


async def _count_others(db: AsyncSession, library_id: uuid.UUID, scope: Scope) -> int:
    if scope.album_id is not None:
        query = (
            select(func.count())
            .select_from(Asset)
            .where(
                album_scope(scope.album_id),
                Asset.library_id != library_id,
                Asset.trashed_at.is_(None),
                displayed(),
            )
        )
        return int(await db.scalar(query) or 0)
    if scope.asset_ids is not None:
        wanted = set(scope.asset_ids)
        found = await db.scalar(
            select(func.count()).select_from(Asset).where(*_own(library_id), Asset.id.in_(wanted))
        )
        return len(wanted) - int(found or 0)
    return 0


async def ids_between(
    db: AsyncSession, library_id: uuid.UUID, scope: Scope, first: uuid.UUID, last: uuid.UUID
) -> list[uuid.UUID]:
    """The photos of one part, as they are now."""
    rows = await db.scalars(
        select(Asset.id)
        .where(*_own(library_id), *_within(scope), Asset.id >= first, Asset.id <= last)
        .order_by(Asset.id)
    )
    return list(rows)


# --- Albums -----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Member:
    asset_id: uuid.UUID
    position: Decimal | None
    added_at: datetime
    taken: datetime
    own: bool = True  # the user's, and not in the trash
    tie: int = 0  # microseconds after ``added_at`` that keep this order without the ids


@dataclass(slots=True)
class AlbumPart:
    """An album as one part sees it."""

    album: Album
    members: list[Member] = field(default_factory=list)  # own photos, in the album's order
    others: int = 0
    cover: str | None = None  # the chosen cover's SHA-256


_TICK = timedelta(microseconds=1)


def in_order(members: Iterable[Member]) -> list[Member]:
    """The album's order (``openphotos.library.order``). Photos added at the same moment come in
    the order they were taken, then by id; ids are not the same after an import, so ``tie`` gives
    each a moment of its own, a microsecond after the one before. Takes every member, the trashed
    too: then a part made after something was deleted still agrees with the parts made before."""
    ordered = sorted(
        members,
        key=lambda m: (
            m.position is None,
            m.position if m.position is not None else Decimal(0),
            m.added_at,
            m.taken,
            m.asset_id,
        ),
    )
    out: list[Member] = []
    last: datetime | None = None  # the moment of the one before
    for member in ordered:
        moment = member.added_at
        if last is not None and out[-1].position == member.position and moment <= last:
            moment = last + _TICK
        out.append(replace(member, tie=(moment - member.added_at) // _TICK))
        last = moment
    return out


async def _albums(
    db: AsyncSession,
    library_id: uuid.UUID,
    asset_ids: Sequence[uuid.UUID],
    *,
    only: uuid.UUID | None,
    empty: bool,
) -> list[AlbumPart]:
    """The user's albums that hold one of these photos (``only``: just that one); with ``empty``
    also those that hold none of the user's photos at all."""
    holding = select(AlbumAsset.album_id).where(AlbumAsset.asset_id.in_(list(asset_ids)))
    wanted: ColumnElement[bool] = Album.id.in_(holding)
    if only is not None:
        wanted = Album.id == only
    elif empty:
        has_own = (
            select(AlbumAsset.asset_id)
            .join(Asset, Asset.id == AlbumAsset.asset_id)
            .where(AlbumAsset.album_id == Album.id, *_own(library_id))
            .correlate(Album)
            .exists()
        )
        wanted = or_(wanted, ~has_own)
    found = await db.scalars(
        select(Album)
        .where(Album.library_id == library_id, wanted)
        .order_by(func.lower(Album.name), Album.id)
    )
    albums = {a.id: AlbumPart(a) for a in found}
    if not albums:
        return []
    rows = await db.execute(
        select(
            AlbumAsset.album_id,
            AlbumAsset.asset_id,
            AlbumAsset.position,
            AlbumAsset.added_at,
            Asset.taken_at_sort,
            Asset.library_id,
            Asset.sha256,
            Asset.trashed_at.is_(None) & Asset.purge_requested_at.is_(None),
        )
        .join(Asset, Asset.id == AlbumAsset.asset_id)
        .where(AlbumAsset.album_id.in_(list(albums)))
    )
    for album_id, asset_id, position, added_at, taken, owner, sha256, live in rows.tuples():
        part = albums[album_id]
        own = live and owner == library_id
        part.members.append(Member(asset_id, position, added_at, taken, own))
        if live and not own:
            part.others += 1
        if own and part.album.cover_asset_id == asset_id:
            part.cover = sha256
    for part in albums.values():
        part.members = [m for m in in_order(part.members) if m.own]
    return list(albums.values())


# --- One part ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Labels:
    """What the archive says about itself. Nothing here decides what is in it."""

    export_id: uuid.UUID
    started: date
    part: int
    parts: int
    album_id: uuid.UUID | None = None
    library: bool = False  # everything: the first part also names the empty albums
    left_out: int = 0  # damaged files the user chose to go without

    @property
    def folder(self) -> str:
        """The archive's one top folder: parts unpacked in the same place do not mix."""
        digits = max(2, len(str(self.parts)))
        return f"openphotos-{self.started.isoformat()}-part-{self.part:0{digits}d}"

    def file_name(self, album: str | None) -> str:
        what = f"{safe_name(album, 'Album')} export" if album else "OpenPhotos export"
        digits = len(str(self.parts))
        which = f" part {self.part:0{digits}d} of {self.parts}" if self.parts > 1 else ""
        return f"{what} {self.started.isoformat()}{which}.zip"


@dataclass(frozen=True, slots=True)
class Archive:
    name: str
    photos: int
    planned: Planned  # ``ref`` is a ``Target``, or the bytes of a sidecar


async def _cameras(db: AsyncSession, assets: Sequence[Asset]) -> dict[uuid.UUID, dict[str, str]]:
    ids = {a.camera_id for a in assets if a.camera_id is not None}
    if not ids:
        return {}
    rows = await db.execute(
        select(Camera.id, Camera.make, Camera.model, Camera.lens).where(Camera.id.in_(list(ids)))
    )
    return {i: {"make": make, "model": model, "lens": lens} for i, make, model, lens in rows}


async def _partners(db: AsyncSession, assets: Sequence[Asset]) -> dict[uuid.UUID, dict[str, str]]:
    ids = [a.paired_with for a in assets if a.paired_with is not None]
    if not ids:
        return {}
    rows = await db.execute(
        select(Asset.id, Asset.file_name, Asset.sha256).where(
            Asset.id.in_(ids), Asset.trashed_at.is_(None)
        )
    )
    return {i: {"fileName": name, "sha256": sha256} for i, name, sha256 in rows}


async def _positions(db: AsyncSession, assets: Sequence[Asset]) -> dict[uuid.UUID, Any]:
    """What the files say, for the photos whose position the user changed."""
    ids = [a.id for a in assets if a.gps_source == "user"]
    if not ids:
        return {}
    rows = await db.execute(
        select(AssetMetadata.asset_id, AssetMetadata.gps_original).where(
            AssetMetadata.asset_id.in_(ids)
        )
    )
    return dict(rows.tuples().all())


async def build(
    db: AsyncSession,
    keyring: Keyring,
    library_id: uuid.UUID,
    asset_ids: Sequence[uuid.UUID],
    labels: Labels,
    *,
    people: bool = False,
    text: bool = False,
) -> Archive:
    """One archive with these photos of the library. Ids that are not the library's, or in the
    trash by now, are not in it. ``people``: with the names of who is in them. ``text``: with what
    was read in them."""
    assets = list(
        await db.scalars(
            select(Asset)
            .where(*_own(library_id), Asset.id.in_(list(asset_ids)))
            .order_by(Asset.id)
            .execution_options(populate_existing=True)
        )
    )
    planned = await downloads.plan(db, keyring, assets, max_files=max(len(assets), 1))
    originals = {e.ref.asset_id: e for e in planned.entries if isinstance(e.ref, Target)}
    cameras = await _cameras(db, assets)
    partners = await _partners(db, assets)
    positions = await _positions(db, assets)
    # Only the JPEG of a pair is looked at for faces and text: its RAW shows the same.
    both = {a.id: [a.id, *([a.paired_with] if a.paired_with else [])] for a in assets}
    who = (
        await names_in(db, library_id, [i for ids in both.values() for i in ids]) if people else {}
    )
    written = (
        await texts_of(db, keyring, library_id, [i for ids in both.values() for i in ids])
        if text
        else {}
    )
    albums = await _albums(
        db,
        library_id,
        list(originals),
        only=labels.album_id,
        empty=labels.library and labels.part == 1,
    )

    tags = await tags_of_photos(db, library_id, list(originals))

    root = labels.folder
    made = datetime.combine(labels.started, time.min)
    names = Names()
    entries: list[ZipEntry] = []

    def add(path: str, data: bytes, modified: datetime = made) -> None:
        entries.append(ZipEntry(f"{root}/{path}", len(data), modified, ref=data))

    in_albums: dict[uuid.UUID, list[dict[str, str]]] = defaultdict(list)
    for part in albums:
        for member in part.members:
            in_albums[member.asset_id].append({"id": str(part.album.id), "name": part.album.name})

    paths: dict[uuid.UUID, str] = {}
    shas = {a.id: a.sha256 for a in assets}
    listed: list[dict[str, Any]] = []
    photo_entries: list[ZipEntry] = []
    for asset in assets:
        original = originals.get(asset.id)
        if original is None:
            continue
        taken = asset.taken_at_local
        path = names.take(f"photos/{taken:%Y-%m}" if taken else "photos/no date", asset.file_name)
        paths[asset.id] = path
        listed.append({"path": path, "sha256": asset.sha256, "bytes": original.size})
        partner = partners.get(asset.paired_with) if asset.paired_with is not None else None
        words = [name for _, name in tags.get(asset.id, [])]
        names_here = sorted({name for i in both[asset.id] for name in who.get(i, [])})
        about = sidecars.photo(
            asset,
            camera=cameras.get(asset.camera_id) if asset.camera_id is not None else None,
            location_original=positions.get(asset.id),
            paired_with=partner,
            albums=in_albums[asset.id],
            tags=words,
            people=names_here if people else None,
            text=next((written[i] for i in both[asset.id] if i in written), "") if text else None,
        )
        xmp = sidecars.xmp(asset, tags=words, people=names_here)
        photo_entries.append(replace(original, name=f"{root}/{path}"))
        for ending, data in ((".json", sidecars.to_json(about)), (".xmp", xmp)):
            name = f"{root}/{path}{ending}"
            photo_entries.append(ZipEntry(name, len(data), original.modified, ref=data))

    manifest = {
        "format": "openphotos-export",
        "version": sidecars.VERSION,
        "exportId": str(labels.export_id),
        "started": labels.started.isoformat(),
        "part": labels.part,
        "parts": labels.parts,
        "albums": len(albums),
        "photos": listed,
        # Named here so that nobody finds out years later.
        "missing": [a.file_name for a in assets if a.id not in originals],
        "leftOutDamaged": labels.left_out,
    }
    add("openphotos-export.json", sidecars.to_json(manifest))
    about_it = {"started": labels.started, "part": labels.part, "parts": labels.parts}
    add("README.txt", sidecars.readme(**about_it, people=people, text=text))
    for part in albums:
        album = part.album
        here = [m for m in part.members if m.asset_id in paths]
        about = {
            "format": "openphotos-album",
            "version": sidecars.VERSION,
            "id": str(album.id),
            "name": album.name,
            "createdAt": sidecars.iso(album.created_at),
            "cover": part.cover,
            "photosInAlbum": len(part.members),
            "photosOfOthers": part.others,
            "photos": [
                {
                    "path": paths[m.asset_id],
                    "sha256": shas[m.asset_id],
                    "position": format(m.position, "f") if m.position is not None else None,
                    "addedAt": sidecars.iso(m.added_at),
                    "tie": m.tie,
                }
                for m in here
            ],
        }
        add(names.take("albums", album.name, ".json"), sidecars.to_json(about))
    entries += photo_entries
    album_name = next((p.album.name for p in albums if p.album.id == labels.album_id), None)
    return Archive(
        name=labels.file_name(album_name),
        photos=len(paths),
        planned=Planned(entries=entries, keks=planned.keks),
    )


async def _once(data: bytes) -> AsyncIterator[bytes]:
    yield data


class Reader:
    """Opens the entries of an archive, and remembers which original it is at."""

    def __init__(self, estore: EncryptedStore, planned: Planned) -> None:
        self._open = downloads.opener(estore, planned.keks)
        self.at: Problem | None = None

    async def __call__(self, entry: ZipEntry) -> AsyncIterator[bytes]:
        if isinstance(entry.ref, bytes):
            self.at = None
            return _once(entry.ref)
        if isinstance(entry.ref, Target):
            self.at = Problem(entry.ref.asset_id, entry.ref.file_name or entry.name)
        return await self._open(entry)
