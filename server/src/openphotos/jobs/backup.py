"""``backup``: an encrypted copy of the database in the bucket, daily and after larger changes.

The worker runs this every 30 minutes, once per server (``jobs.periodic``), and it does nothing
unless the last good backup is about a day old, or is at least 6 hours old and 25 photos or albums
changed since, the last of them 30 minutes ago or more (``backups.service.backup_due``). So there is
no fixed time to miss: a worker that was asleep, restarted or down makes the backup when it is next
up, and one made by hand counts too. A sleeping worker is not woken for it: it looks in its hourly
wake-up. A run that is interrupted leaves nothing behind and starts again.

It takes one job slot and one database connection, and does not lock out readers or writers. Uploads
do not wait for it. Its priority is high because it is short: behind a long import it would not run
for days.
"""

from openphotos.backups import service as backups
from openphotos.backups.pg import PgUnusable
from openphotos.jobs.registry import JobContext, PermanentError, register
from openphotos.jobs.stages import STAGE_BACKUP
from openphotos.keys.sql import SqlKeyRepository
from openphotos.storage.errors import StorageError
from openphotos.storage.factory import StorageNotConfigured


@register(STAGE_BACKUP, version="1", concurrency=1, timeout=backups.BACKUP_SECONDS + 900)
async def backup(ctx: JobContext) -> None:
    try:
        store = await ctx.object_store()
    except StorageNotConfigured:
        return  # no bucket yet
    repo = SqlKeyRepository(ctx.session)
    if not await backups.backup_due(repo, store):
        return
    try:
        await backups.run_backup(ctx.keyring, repo, store, ctx.settings)
    except PgUnusable as exc:
        raise PermanentError(str(exc)) from exc  # the next run looks again
    try:
        await backups.prune_backups(
            repo,
            store,
            keep_daily=ctx.settings.backup_keep_daily,
            keep_weekly=ctx.settings.backup_keep_weekly,
        )
    except StorageError:  # the backup is good; the next one prunes
        await repo.rollback()
        ctx.log.warning("old backups could not be deleted", exc_info=True)
