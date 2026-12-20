"""Built-in stages: ``noop`` does nothing, ``selftest`` follows its payload. For tests and smoke
checks (``openphotos`` can enqueue them by hand); no pipeline stage uses them.

``selftest`` payload keys, all optional:

* ``sleep``: seconds to wait before finishing
* ``fail_times``: raise on the first N attempts, then succeed
* ``permanent``: raise ``PermanentError`` (straight to ``dead``)
"""

import asyncio

from openphotos.jobs.registry import JobContext, PermanentError, register


@register("noop", version="1", concurrency=8, timeout=30)
async def noop(ctx: JobContext) -> None:
    return None


@register("selftest", version="1", concurrency=4, timeout=60)
async def selftest(ctx: JobContext) -> None:
    payload = ctx.job.payload
    sleep = float(payload.get("sleep", 0))
    if sleep:
        await asyncio.sleep(sleep)
    if payload.get("permanent"):
        raise PermanentError("selftest: permanent failure requested")
    if ctx.job.attempts <= int(payload.get("fail_times", 0)):
        raise RuntimeError(f"selftest: failing attempt {ctx.job.attempts}")
