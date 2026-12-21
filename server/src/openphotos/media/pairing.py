"""RAW+JPEG pairs (OP-027): one shot saved twice by the camera shows as one item.

Two assets of the same library are a pair when

* their file names have the same stem, compared case-insensitively (``IMG_0042.CR3`` and
  ``img_0042.jpg``), and
* one is a RAW photo and the other a JPEG or HEIF photo, neither trashed, and
* their capture times (``taken_at_local``, the wall clock read from EXIF) differ by at most
  ``MAX_SKEW_SECONDS``, and both came from a real capture stamp (EXIF, XMP, IPTC, GPS), not a
  fallback such as the file name or the upload time.

A pair is recorded in ``assets.paired_with`` on both rows (each points at the other). The JPEG is
the display source: the client shows the JPEG's tile and omits a RAW that has a ``paired_with``
(``is_raw`` and ``paired_with`` set), offering the RAW as the "download original (RAW)" action of
the same item. Both stay independent assets: each has its own original, derivatives and download.
A RAW is never paired with a RAW, and an asset that already has a partner is left alone, so a
rename or a second JPEG export of the same shot does not steal the pair.

``link_pair`` runs at the end of the ``metadata`` stage, when the capture time is known; whichever
of the two files finishes its metadata second finds the other and links them. An advisory lock on
the library and stem orders the two when they finish at the same time.
"""

from datetime import timedelta
from pathlib import PurePosixPath, PureWindowsPath

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.db.models import Asset

MAX_SKEW_SECONDS = 2
DISPLAY_MIMES = ("image/jpeg", "image/heic", "image/heif")
# A capture time that says when the picture was taken, not when a file was made or saved.
CAPTURE_SOURCES = ("exif", "exif-no-tz", "exif-other", "xmp", "iptc", "gps")


def stem_of(file_name: str) -> str:
    """The file name without directory and extension, lower-cased."""
    name = PureWindowsPath(file_name).name if "\\" in file_name else PurePosixPath(file_name).name
    return name.rsplit(".", 1)[0].casefold() if "." in name else name.casefold()


def _has_capture_time(asset: Asset) -> bool:
    return asset.taken_at_local is not None and asset.taken_at_source in CAPTURE_SOURCES


async def link_pair(session: AsyncSession, asset: Asset) -> Asset | None:
    """Pair ``asset`` with its RAW or JPEG partner if there is exactly one candidate. Returns the
    partner when a link was made. Does not commit."""
    if asset.paired_with is not None or asset.kind != "photo" or asset.trashed_at is not None:
        return None
    if not _has_capture_time(asset) or asset.taken_at_local is None:
        return None
    if not asset.is_raw and asset.mime not in DISPLAY_MIMES:
        return None
    stem = stem_of(asset.file_name)
    # The two files of a pair are usually processed at the same time, each in its own transaction,
    # and neither would see the other's capture time before it commits. One lock per library and
    # stem, held to the end of the transaction, makes the second wait for the first's commit; its
    # query then runs on a fresh snapshot (read committed) and finds the partner.
    lock_key = func.hashtextextended(f"pair:{asset.library_id}:{stem}", 0)
    await session.execute(select(func.pg_advisory_xact_lock(lock_key)))
    skew = timedelta(seconds=MAX_SKEW_SECONDS)
    query = select(Asset).where(
        Asset.library_id == asset.library_id,
        Asset.id != asset.id,
        Asset.kind == "photo",
        Asset.paired_with.is_(None),
        Asset.trashed_at.is_(None),
        Asset.taken_at_source.in_(CAPTURE_SOURCES),
        Asset.taken_at_local.between(asset.taken_at_local - skew, asset.taken_at_local + skew),
        Asset.is_raw.is_(not asset.is_raw),
        func.lower(Asset.file_name).like(stem.replace("%", r"\%").replace("_", r"\_") + ".%", "\\"),
    )
    if asset.is_raw:
        query = query.where(Asset.mime.in_(DISPLAY_MIMES))
    candidates = [
        c for c in (await session.execute(query)).scalars() if stem_of(c.file_name) == stem
    ]
    if len(candidates) != 1:  # none, or ambiguous: leave them separate
        return None
    partner = candidates[0]
    asset.paired_with = partner.id
    partner.paired_with = asset.id
    await session.flush()
    return partner
