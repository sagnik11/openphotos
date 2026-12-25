"""Pipeline stage names, shared so the enqueuing side (upload completion) and the handlers agree.

The ``metadata`` stage reads the original once to resolve the capture date, GPS, camera and
video facts; later stages (``place``, ``thumb`` ...) depend on its output. It queues ``place``
itself, for a photo that has a position.

Upload completion (OP-023, ``openphotos.uploads.service``) enqueues ``metadata`` and ``thumb`` for
every new asset and ``video`` for videos. For a video the ``thumb`` job does nothing: the ``video``
stage (``openphotos.jobs.video``, OP-028) makes the poster, thumbnails and proxy. The two
``upload-*`` stages belong to the upload service (``openphotos.uploads.jobs``).
"""

STAGE_METADATA = "metadata"
# Place names (OP-025, ``openphotos.jobs.places``): ``place`` for one asset, ``place-backfill``
# (per library, periodic, no payload) for every asset whose place is missing or outdated.
STAGE_PLACE = "place"
STAGE_PLACE_BACKFILL = "place-backfill"
STAGE_THUMB = "thumb"  # payload: {"kind": "photo" | "video", "raw": bool}
# The large preview, when ``thumb`` skipped it because other photos were waiting for their
# thumbnails (``openphotos.jobs.thumbs``).
STAGE_PREVIEW = "preview"
STAGE_VIDEO = "video"
# Deep zoom (OP-039, ``openphotos.jobs.tiles``): queued by ``thumb`` for photos above the size
# threshold, and for existing ones by ``tiles-backfill`` (per library, periodic, no payload).
STAGE_TILES = "tiles"
STAGE_TILES_BACKFILL = "tiles-backfill"
# Photos in shared albums (OP-063, ``openphotos.jobs.location``): how to send them without their
# location. Per library, no payload.
STAGE_LOCATION_CHECK = "location-check"
# Smart search and people (``openphotos.ml``). ``embed``, ``faces`` and ``text`` belong to an asset
# and have no payload; ``people-group`` is per library; ``ml-backfill`` is periodic and instance
# wide.
STAGE_EMBED = "embed"
STAGE_FACES = "faces"
STAGE_TEXT = "text"
STAGE_PEOPLE_GROUP = "people-group"
STAGE_ML_BACKFILL = "ml-backfill"
STAGE_UPLOAD_VERIFY = "upload-verify"  # payload: {"uploadId": str}
STAGE_UPLOAD_CLEANUP = "upload-cleanup"  # payload: {"uploadId": str}

# Trash and storage housekeeping (OP-031, ``openphotos.library.purge``, ``.orphans``). None of
# these belong to an asset (the job row would be deleted with it), so their payloads are empty and
# the database is the work list.
STAGE_TRASH_PURGE = "trash-purge"  # deletes the assets marked ``purge_requested_at``
STAGE_TRASH_SWEEP = "trash-sweep"  # hourly, per library: marks expired trash, queues a purge
STAGE_ORPHAN_SWEEP = "orphan-sweep"  # instance wide (attached to the oldest library's row)

# Originals without a row become photos (``openphotos.library.bring_back``). Only when the owner
# starts it. Instance wide, no payload.
STAGE_BRING_BACK = "bring-back"

# The bucket copies of the wrapped keys (``openphotos.jobs.keys``). Instance wide, no payload.
STAGE_KEY_COPIES = "key-copies"

# The daily database backup (``openphotos.jobs.backup``). Instance wide, no payload.
STAGE_BACKUP = "backup"

# What people wait for, or what must not be late: while a job of these is due, no ``quiet`` stage
# starts one.
STAGES_AHEAD = frozenset(
    {
        STAGE_METADATA,
        STAGE_PLACE,
        STAGE_THUMB,
        STAGE_PREVIEW,
        STAGE_VIDEO,
        STAGE_UPLOAD_VERIFY,
        STAGE_BACKUP,
    }
)
