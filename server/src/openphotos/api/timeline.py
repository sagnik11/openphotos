"""The timeline index and rows by id (OP-034).

* ``POST /api/timeline/index``: the filtered timeline as one compact binary payload
  (``openphotos.library.timeline``; the format is in server/README.md, "Timeline index"), with a
  strong ETag. ``If-None-Match`` with the current ETag answers 304. gzip when the client accepts it.
* ``POST /api/assets/rows``: full rows for up to 500 ids, for the items near the viewport.

Access is the listing's: the user's own library (not in the trash), or an album they own or that
is shared with them (an album nobody shared with them answers 404, as for one that does not exist).
"""

import uuid
from typing import Annotated, Literal

import anyio
from fastapi import APIRouter, Depends, Header, Response
from pydantic import Field

from openphotos.api.errors import api_error, error_responses
from openphotos.api.filters import FilterBody, prepare_filter
from openphotos.api.keys import require_keys_ready
from openphotos.api.library import Lib
from openphotos.api.schemas import ApiModel, RequestModel
from openphotos.auth.deps import Db, reads_only
from openphotos.db.models import Asset, Library
from openphotos.library import timeline
from openphotos.library.filters import DEFAULT_SORT, Sort
from openphotos.library.listing import rows_and_seq
from openphotos.library.order import ALBUM_SORT
from openphotos.library.rows import AssetRow, build_rows, row_select
from openphotos.media.access import can_read_filter
from openphotos.sharing.location import grants_of

router = APIRouter(
    tags=["timeline"],
    dependencies=[Depends(require_keys_ready)],
    responses=error_responses(401, 403, 404, 409),
)

MAX_ROW_IDS = 500
# Below this the payload is sent as it is: gzip would save little and cost a round of CPU.
GZIP_MIN_BYTES = 1024


class IndexQuery(FilterBody):
    """The shared filter (``POST /api/assets/query``) without paging, plus the order."""

    # "album": the manual order of the one album in the filter (openphotos.library.order).
    sort: Sort | Literal["album"] = DEFAULT_SORT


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


INDEX_DESCRIPTION = f"""The filtered timeline in the order `sort` names (newest capture first by
default), as `{timeline.MEDIA_TYPE}` (format:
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
@reads_only
async def timeline_index(
    body: IndexQuery,
    lib: Lib,
    db: Db,
    if_none_match: Annotated[str | None, Header()] = None,
    accept_encoding: Annotated[str | None, Header()] = None,
) -> Response:
    flt = await prepare_filter(db, lib.user_id, lib.library_id, body.to_filter())
    if body.sort == ALBUM_SORT and flt.album_id is None:
        raise api_error(422, "album_sort_needs_album", "Album order needs exactly one album.")
    rows = None
    if if_none_match is None and not flt.albums:
        # The app opens: nothing to compare with, and one library in scope. One statement less.
        rows, seq = await timeline.index_rows_and_seq(db, lib.library_id, flt, body.sort)
        seqs = {lib.library_id: seq}
    else:
        # Read before the rows: a change after it may already be in the payload, none before it
        # is missing.
        libraries = await timeline.scope_libraries(db, lib.library_id, flt.albums)
        seqs = await timeline.sequences(db, libraries)
    # Without albums the scope is the viewer's own library, where the choices change nothing.
    grants = await grants_of(db, lib.library_id) if flt.albums else []
    tag = timeline.index_etag(lib.library_id, flt, seqs, body.sort, grants)
    headers = {
        "Cache-Control": "private, no-cache",
        "Vary": "Accept-Encoding",
    }
    if rows is None and _matches(if_none_match, tag):
        return Response(status_code=304, headers={**headers, "ETag": f'"{tag}"'})
    sync_token = seqs.get(lib.library_id, 0)
    if rows is None:
        rows = await timeline.index_rows(db, lib.library_id, flt, body.sort)
    await db.rollback()  # nothing to write; frees the connection before the CPU work
    payload = await anyio.to_thread.run_sync(timeline.encode_index, rows, sync_token)
    if len(payload) >= GZIP_MIN_BYTES and _accepts_gzip(accept_encoding):
        payload = await anyio.to_thread.run_sync(timeline.gzip_payload, payload)
        headers["Content-Encoding"] = "gzip"
        headers["ETag"] = f'"{tag}-gzip"'
    else:
        headers["ETag"] = f'"{tag}"'
    headers["X-OpenPhotos-Sync-Token"] = str(sync_token)
    headers["X-OpenPhotos-Index-Key"] = "uploaded" if body.sort.startswith("uploaded") else "taken"
    return Response(content=payload, media_type=timeline.MEDIA_TYPE, headers=headers)


# --- Rows by id -------------------------------------------------------------------------------


class RowsQuery(RequestModel):
    ids: list[uuid.UUID] = Field(min_length=1, max_length=MAX_ROW_IDS)


class RowsOut(ApiModel):
    items: list[AssetRow]  # in the order asked, each id once
    missing: list[uuid.UUID]  # gone, in the trash, or not readable: drop them
    sync_token: str


@router.post("/assets/rows", response_model=RowsOut)
@reads_only
async def asset_rows(body: RowsQuery, lib: Lib, db: Db) -> RowsOut:
    """Rows (the listing's fields) for up to 500 ids: assets of the user's library that are not
    in the trash, and assets of albums shared with them. Anything else is in ``missing``, the
    same as an id that does not exist."""
    wanted = list(dict.fromkeys(body.ids))
    found, token = await rows_and_seq(
        db,
        lib.library_id,
        row_select()
        .join(Library, Library.id == Asset.library_id)
        .where(
            Asset.id.in_(wanted),
            Asset.trashed_at.is_(None),
            Asset.purge_requested_at.is_(None),
            can_read_filter(lib.user_id),
        ),
    )
    rows = {row.id: row for row in await build_rows(db, found, viewer_library=lib.library_id)}
    return RowsOut(
        items=[rows[i] for i in wanted if i in rows],
        missing=[i for i in wanted if i not in rows],
        sync_token=str(token),
    )
