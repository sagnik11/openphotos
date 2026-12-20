"""Retry with exponential backoff for transient storage errors.

Adapters wrap each idempotent provider call in ``retry_async`` so callers only see a
``StorageUnavailable`` or ``Throttled`` after the retries are exhausted. Only errors whose
``retryable`` flag is true are retried; everything else surfaces immediately.
"""

import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TypeVar

import anyio

from openphotos.storage.errors import StorageError

T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    attempts: int = 5  # total tries, including the first
    base_delay_s: float = 0.2
    max_delay_s: float = 5.0
    jitter: float = 0.25  # fraction of the delay, added at random

    def delay(self, failed_attempts: int) -> float:
        base = min(self.max_delay_s, self.base_delay_s * 2 ** (failed_attempts - 1))
        return base + random.uniform(0, base * self.jitter)  # noqa: S311 - jitter, not security


DEFAULT_POLICY = RetryPolicy()


async def retry_async(
    fn: Callable[[], Awaitable[T]],
    policy: RetryPolicy = DEFAULT_POLICY,
    *,
    sleep: Callable[[float], Awaitable[None]] = anyio.sleep,
) -> T:
    """Call ``fn`` until it succeeds, a non-retryable error is raised, or attempts run out."""
    attempt = 0
    while True:
        attempt += 1
        try:
            return await fn()
        except StorageError as exc:
            if not exc.retryable or attempt >= policy.attempts:
                raise
        await sleep(policy.delay(attempt))
