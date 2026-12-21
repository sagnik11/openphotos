"""Pipeline stage names, shared so the enqueuing side (upload completion) and the handlers agree.

The ``metadata`` stage reads the original once to resolve the capture date, GPS, camera and
video facts; later stages (``place``, ``thumb`` ...) depend on its output.

Upload completion (OP-023, ``openphotos.uploads.service``) enqueues ``metadata`` and ``thumb`` for
every new asset and ``video`` for videos; ``thumb`` and ``video`` are handled by later issues and
wait in the queue until then. The two ``upload-*`` stages belong to the upload service
(``openphotos.uploads.jobs``).
"""

STAGE_METADATA = "metadata"
STAGE_THUMB = "thumb"  # payload: {"kind": "photo" | "video", "raw": bool}
STAGE_VIDEO = "video"
STAGE_UPLOAD_VERIFY = "upload-verify"  # payload: {"uploadId": str}
STAGE_UPLOAD_CLEANUP = "upload-cleanup"  # payload: {"uploadId": str}
