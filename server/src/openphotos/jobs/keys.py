"""``key-copies``: keeps a readable copy of every key in the bucket.

Every 15 minutes, once per server (``jobs.periodic``), the worker reads back the wrapped keys under
``keys/`` and ``meta/instance.json``, writes what is missing and replaces what is damaged or stale
(``openphotos.keys.publish``). It repairs instances that were set up before keys were published with
the bucket, copies someone deleted, and a bucket that was swapped for another one through the
environment. Uploads do not depend on it: each checks its own key (``openphotos.keys.copies``).

The outcome is recorded for the key status. A bucket that does not answer fails the job, which
retries with backoff; a key the bucket disagrees about cannot be fixed by trying again and is only
reported.
"""

from openphotos.jobs.registry import JobContext, register
from openphotos.jobs.stages import STAGE_KEY_COPIES
from openphotos.keys import lifecycle
from openphotos.keys.sql import SqlKeyRepository
from openphotos.storage.factory import StorageNotConfigured


@register(STAGE_KEY_COPIES, version="1", concurrency=1, timeout=1800.0)
async def key_copies(ctx: JobContext) -> None:
    try:
        store = await ctx.object_store()
    except StorageNotConfigured:
        return  # no bucket yet: saving the connection publishes the keys
    report = await lifecycle.publish_keys(ctx.keyring, SqlKeyRepository(ctx.session), store)
    if report.written or report.repaired:
        ctx.log.warning(
            "key copies were missing from the bucket and are back",
            extra={"written": len(report.written), "repaired": len(report.repaired)},
        )
