"""Speed checks that do not depend on how fast the machine is today.

One shared CI runner takes nearly twice as long as another, and then every figure is nearly twice as
high. So a figure is compared with a fixed piece of work that is timed right before and right
after it: ``Yardstick``. What is asserted is how many times as long as that something takes.
"""

import gc
import json
import statistics
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager

from fastapi import FastAPI
from sqlalchemy import text

# Sorting, grouping and hashing in Postgres, then rows and JSON in Python, as the big reads of the
# library do. It touches no table, so no change to the app, its indexes or its data changes it.
WORK = """
SELECT g % 5000 AS bucket, count(*) AS n, max(md5(g::text)) AS digest, min(g * 0.5) AS half
FROM generate_series(1, 100000) AS g GROUP BY 1 ORDER BY 3
"""


@contextmanager
def no_collecting() -> Iterator[None]:
    """Python's garbage collector stays out of the timed calls. A full pass goes over all that the
    test run has loaded so far, several hundred milliseconds of it: a server's heap is smaller."""
    gc.collect()
    gc.disable()
    try:
        yield
    finally:
        gc.enable()


class Yardstick:
    def __init__(self, app: FastAPI) -> None:
        self.app = app
        self.all_ms: list[float] = []

    async def measure(self) -> float:
        """Milliseconds the fixed work takes now, the middle one of three."""
        took: list[float] = []
        async with self.app.state.engine.connect() as conn:
            for setting in ("jit = off", "max_parallel_workers_per_gather = 0"):
                await conn.execute(text(f"SET LOCAL {setting}"))
            with no_collecting():
                for _ in range(3):
                    started = time.perf_counter()
                    rows = (await conn.execute(text(WORK))).all()
                    json.dumps([[r.bucket, r.n, r.digest, float(r.half)] for r in rows])
                    took.append((time.perf_counter() - started) * 1000)
        self.all_ms += took
        return statistics.median(took)

    def report(self, rounds: Mapping[str, Sequence[float]]) -> str:
        figures = ", ".join(f"{name} {min(values):.2f}" for name, values in rounds.items())
        middle, most = statistics.median(self.all_ms), max(self.all_ms)
        return f"in yardsticks of {middle:.0f} ms (at most {most:.0f}): {figures}"


def allowed(usual: float) -> float:
    """Twice the usual, and a little more for what is over in a few milliseconds."""
    return 2 * usual + 0.3


def too_slow(rounds: Mapping[str, Sequence[float]], usual: Mapping[str, float]) -> dict[str, str]:
    """What took clearly longer than usual, both in yardsticks. The best round counts."""
    assert rounds.keys() == usual.keys()
    return {
        name: f"{min(values):.2f} yardsticks, usually {usual[name]}"
        for name, values in rounds.items()
        if min(values) > allowed(usual[name])
    }
