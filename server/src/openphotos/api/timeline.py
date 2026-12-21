"""The timeline index and rows by id (OP-034).

* ``POST /api/timeline/index``: the filtered timeline as one compact binary payload
  (``openphotos.library.timeline``; the format is in server/README.md, "Timeline index"), with a
  strong ETag. ``If-None-Match`` with the current ETag answers 304. gzip when the client accepts it.
* ``POST /api/assets/rows``: full rows for up to 500 ids, for the items near the viewport.

Access is the listing's: the user's own library (not in the trash), or an album they own or that
is shared with them (an album nobody shared with them answers 404, as for one that does not exist).
"""

import uuid
from typing import Annotated

import anyio
from fastapi import APIRouter, Depends, Header, Response
from pydantic import Field, NaiveDatetime, StringConstraints, model_validator

from openphotos.api.errors import api_error, error_responses
from openphotos.api.keys import require_keys_ready
from openphotos.api.library import Lib
from openphotos.api.schemas import ApiModel, RequestModel
from openphotos.auth.deps import Db
from openphotos.db.models import Asset, Library
from openphotos.library import timeline
from openphotos.library.listing import last_seq
from openphotos.library.rows import AssetRow, build_rows, row_select
from openphotos.media.access import can_read_filter
from openphotos.sharing.access import album_access

router = APIRouter(
    tags=["timeline"],
    dependencies=[Depends(require_keys_ready)],
    responses=error_responses(401, 403, 404, 409),
)

MAX_ROW_IDS = 500
# Below this the payload is sent as it is: gzip would save little and cost a round of CPU.
GZIP_MIN_BYTES = 1024


class IndexQuery(RequestModel):
    """The listing's filter (``POST /api/assets/query``) without paging, plus kind and dates."""

    favorite: bool = False
    album_id: uuid.UUID | None = None
    q: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] | None = None
    include_raw_pairs: bool = False
    kind: timeline.Kind | None = None
    # On the timeline key (the capture wall clock): from inclusive, to exclusive. A date alone
    # means its midnight. No time zone: the key is never converted.
    taken_from: NaiveDatetime | None = None
    taken_to: NaiveDatetime | None = None

    @model_validator(mode="after")
    def _range(self) -> "IndexQuery":
        if self.taken_from and self.taken_to and self.taken_from >= self.taken_to:
            raise ValueError("takenFrom must be before takenTo")
        return self

    def to_filter(self) -> timeline.IndexFilter:
        return timeline.IndexFilter(
            favorite=self.favorite,
            album_id=self.album_id,
            q=self.q or None,
            include_raw_pairs=self.include_raw_pairs,
            kind=self.kind,
            taken_from=self.taken_from,
            taken_to=self.taken_to,
        )


def _accepts_gzip(header: str | None) -> bool:
    for part in (header or "").split(","):
        name, _, params = part.strip().partition(";")
        if name.strip().lower() not in ("gzip", "*"):
            continue
        q = params.strip().lower()
        if q.startswith("q="):
            try:
                return float(q[2:]) > 0
            except ValueError:
                return False
        return True
    return False


def _matches(if_none_match: str | None, tag: str) -> bool:
    """Weak comparison, as If-None-Match uses; the ``-gzip`` suffix names the same content."""
    for candidate in (if_none_match or "").split(","):
        value = candidate.strip()
        if value == "*":
            return True
        value = value.removeprefix("W/").strip('"').removesuffix("-gzip")
        if value == tag:
            return True
    return False


INDEX_DESCRIPTION = f"""The filtered timeline, newest first, as `{timeline.MEDIA_TYPE}` (format:
server/README.md, "Timeline index"). Send the ETag back in `If-None-Match` to get 304 when nothing
changed. A POST is never cached by a browser: keep the payload and the ETag yourself."""


@router.post(
    "/timeline/index",
    response_class=Response,
    description=INDEX_DESCRIPTION,
    responses={
        200: {"content": {timeline.MEDIA_TYPE: {}}, "description": "The index"},
        304: {"description": "Not modified"},
    },
)
async def timeline_index(
    body: IndexQuery,
    lib: Lib,
    db: Db,
    if_none_match: Annotated[str | None, Header()] = None,
    accept_encoding: Annotated[str | None, Header()] = None,
) -> Response:
    flt = body.to_filter()
    if (
        flt.album_id is not None
        and await album_access(db, lib.user_id, lib.library_id, flt.album_id) is None
    ):
        raise api_error(404, "not_found", "No such album.")
    # Read before the rows (as the listing does): a change after it may already be in the
    # payload, none before it is missing.
    libraries = await timeline.scope_libraries(db, lib.library_id, flt.album_id)
    seqs = await timeline.sequences(db, libraries)
    tag = timeline.index_etag(lib.library_id, flt, seqs)
    headers = {
        "Cache-Control": "private, no-cache",
        "Vary": "Accept-Encoding",
    }
    if _matches(if_none_match, tag):
        return Response(status_code=304, headers={**headers, "ETag": f'"{tag}"'})
    sync_token = seqs.get(lib.library_id, 0)
    rows = await timeline.index_rows(db, lib.library_id, flt)
    await db.rollback()  # nothing to write; frees the connection before the CPU work
    payload = await anyio.to_thread.run_sync(timeline.encode_index, rows, sync_token)
    if len(payload) >= GZIP_MIN_BYTES and _accepts_gzip(accept_encoding):
        payload = await anyio.to_thread.run_sync(timeline.gzip_payload, payload)
        headers["Content-Encoding"] = "gzip"
        headers["ETag"] = f'"{tag}-gzip"'
    else:
        headers["ETag"] = f'"{tag}"'
    headers["X-OpenPhotos-Sync-Token"] = str(sync_token)
    return Response(content=payload, media_type=timeline.MEDIA_TYPE, headers=headers)


# --- Rows by id -------------------------------------------------------------------------------


class RowsQuery(RequestModel):
    ids: list[uuid.UUID] = Field(min_length=1, max_length=MAX_ROW_IDS)


class RowsOut(ApiModel):
    items: list[AssetRow]  # in the order asked, each id once
    missing: list[uuid.UUID]  # gone, in the trash, or not readable: drop them
    sync_token: str


@router.post("/assets/rows", response_model=RowsOut)
async def asset_rows(body: RowsQuery, lib: Lib, db: Db) -> RowsOut:
    """Rows (the listing's fields) for up to 500 ids: assets of the user's library that are not
    in the trash, and assets of albums shared with them. Anything else is in ``missing``, the
    same as an id that does not exist."""
    wanted = list(dict.fromkeys(body.ids))
    token = await last_seq(db, lib.library_id)
    result = await db.execute(
        row_select()
        .join(Library, Library.id == Asset.library_id)
        .where(
            Asset.id.in_(wanted),
            Asset.trashed_at.is_(None),
            Asset.purge_requested_at.is_(None),
            can_read_filter(lib.user_id),
        )
    )
    found = [(a, s) for a, s in result.tuples()]
    rows = {row.id: row for row in await build_rows(db, found, viewer_library=lib.library_id)}
    return RowsOut(
        items=[rows[i] for i in wanted if i in rows],
        missing=[i for i in wanted if i not in rows],
        sync_token=str(token),
    )
