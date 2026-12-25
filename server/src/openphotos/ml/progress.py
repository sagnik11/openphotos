"""How long the indexing takes, what it costs, and when the owner is asked first (``ml_progress``).

The first ``TRIAL`` photos are timed. If the rest would then cost more than ``ASK_ABOVE_USD``, the
state becomes ``needs_ok`` and nothing more is done until the owner says "Continue", which allows
what was estimated and half as much again. A server that does not know its price never asks.
"""

from collections.abc import Mapping
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.config import Settings
from openphotos.ml.features import Feature
from openphotos.ml.prices import price

PREPARING = "preparing"
INDEXING = "indexing"
IDLE = "idle"
NEEDS_OK = "needs_ok"
FAILED = "failed"

TRIAL = 20
ASK_ABOVE_USD = 1.00
HEADROOM = 1.5
ERROR_LIMIT = 500


async def set_state(
    db: AsyncSession,
    feature: Feature,
    state: str,
    *,
    error: str | None = None,
    allowance_usd: float | None = None,
) -> None:
    await db.execute(
        text(
            "INSERT INTO ml_progress AS p (feature, state, last_error, updated_at) "
            "VALUES (:feature, :state, :error, now()) "
            "ON CONFLICT (feature) DO UPDATE SET state = EXCLUDED.state, "
            "last_error = EXCLUDED.last_error, updated_at = now(), "
            "allowance_usd = COALESCE(CAST(:allowance AS double precision), p.allowance_usd)"
        ),
        {
            "feature": feature.name,
            "state": state,
            "error": error[:ERROR_LIMIT] if error else None,
            "allowance": allowance_usd,
        },
    )


async def record(
    db: AsyncSession,
    settings: Settings,
    feature: Feature,
    *,
    seconds: float,
    cpu_seconds: float,
    preparing: tuple[float, float] = (0.0, 0.0),
    timed: bool = True,
) -> bool:
    """One photo is done, and took this long (``jobs.limits.Quiet.took``: the time that passed, not
    that of the model alone). Not ``timed``: there was nothing to do for it. ``preparing``: seconds
    and processor seconds for loading the models, which cost money but say nothing about the next.
    Returns whether ``ml-backfill`` should look: the queue is empty, or it is time to compare the
    cost again."""
    rate = price(settings.worker_price)
    cost = rate.cost(seconds + preparing[0], cpu_seconds + preparing[1]) if rate else None
    row = (
        await db.execute(
            text(
                "INSERT INTO ml_progress AS p "
                "(feature, state, items_timed, seconds, cpu_seconds, cost_usd, updated_at) "
                "VALUES (:feature, 'indexing', :timed, :seconds, :cpu, :cost, now()) "
                "ON CONFLICT (feature) DO UPDATE SET "
                "state = CASE WHEN p.state = 'needs_ok' THEN p.state ELSE 'indexing' END, "
                "items_timed = p.items_timed + EXCLUDED.items_timed, "
                "seconds = p.seconds + EXCLUDED.seconds, "
                "cpu_seconds = p.cpu_seconds + EXCLUDED.cpu_seconds, "
                "cost_usd = COALESCE(p.cost_usd + EXCLUDED.cost_usd, "
                "EXCLUDED.cost_usd, p.cost_usd), "
                "last_error = NULL, updated_at = now() "
                "RETURNING items_timed, NOT EXISTS (SELECT 1 FROM jobs "
                "WHERE stage = :stage AND status = 'queued') AS last"
            ),
            {
                "feature": feature.name,
                "stage": feature.stage,
                "timed": int(timed),
                "seconds": seconds if timed else 0.0,
                "cpu": cpu_seconds if timed else 0.0,
                "cost": cost,
            },
        )
    ).one()
    return bool(row.last) or (timed and row.items_timed % TRIAL == 0)


def pace(row: Mapping[str, Any] | None) -> float | None:
    """Seconds for one photo, going by those timed."""
    return row["seconds"] / row["items_timed"] if row and row["items_timed"] else None


def cost_of(settings: Settings, row: Mapping[str, Any] | None, left: int) -> float | None:
    """What ``left`` more photos cost, going by those timed (``row`` of ``ml_progress``)."""
    rate = price(settings.worker_price)
    if rate is None or row is None or not row["items_timed"]:
        return None
    return left * rate.cost(row["seconds"], row["cpu_seconds"]) / row["items_timed"]


def must_ask(settings: Settings, row: Mapping[str, Any] | None, left: int) -> bool:
    rest = cost_of(settings, row, left)
    if rest is None or row is None or row["items_timed"] < TRIAL or rest <= ASK_ABOVE_USD:
        return False
    return bool((row["cost_usd"] or 0.0) + rest > row["allowance_usd"])


def allowance(settings: Settings, row: Mapping[str, Any], left: int) -> float:
    """What "Continue" allows in total."""
    rest = cost_of(settings, row, left) or 0.0
    return float((row["cost_usd"] or 0.0) + max(rest * HEADROOM, ASK_ABOVE_USD))
