"""What a second of the worker costs (``prices.json``, with the date the prices were read).

``OPENPHOTOS_WORKER_PRICE`` names the entry, for example ``cloudflare/standard-4``; the Cloudflare
deployment sets it. Without it the server does not know its price: every cost is ``None``.

Memory and disk are billed for as long as the container runs, processor time as it is used. What the
platform gives away for free each month is not taken off, so the real bill may be smaller.
"""

import json
from dataclasses import dataclass
from functools import cache
from pathlib import Path

PRICES = Path(__file__).with_name("prices.json")


@dataclass(frozen=True)
class Price:
    per_second: float  # memory and disk
    per_cpu_second: float

    def cost(self, seconds: float, cpu_seconds: float) -> float:
        return seconds * self.per_second + cpu_seconds * self.per_cpu_second


@cache
def price(name: str | None) -> Price | None:
    """``None`` for no name and for one that is not in the file."""
    if not name or "/" not in name:
        return None
    platform, _, instance = name.partition("/")
    rates = json.loads(PRICES.read_text(encoding="utf-8")).get(platform)
    size = rates["instances"].get(instance) if isinstance(rates, dict) else None
    if size is None:
        return None
    return Price(
        per_second=size["memoryGib"] * rates["gibSecondUsd"]
        + size["diskGb"] * rates["gbSecondUsd"],
        per_cpu_second=rates["vcpuSecondUsd"],
    )
