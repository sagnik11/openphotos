import pytest

from openphotos.storage import (
    MemoryStore,
    NotFound,
    PermissionDenied,
    RetryPolicy,
    StorageUnavailable,
    Throttled,
    retry_async,
)


class Flaky:
    """Fault injector: raises ``error`` for the first ``failures`` calls, then delegates."""

    def __init__(self, store: MemoryStore, failures: int, error: Exception) -> None:
        self.store, self.failures, self.error, self.calls = store, failures, error, 0

    async def head(self, key: str):  # noqa: ANN201
        self.calls += 1
        if self.calls <= self.failures:
            raise self.error
        return await self.store.head(key)


@pytest.fixture
def sleeps() -> list[float]:
    return []


@pytest.fixture
def sleep(sleeps: list[float]):  # noqa: ANN201
    async def fake(seconds: float) -> None:
        sleeps.append(seconds)

    return fake


POLICY = RetryPolicy(attempts=4, base_delay_s=1.0, max_delay_s=3.0, jitter=0.0)


@pytest.mark.anyio
@pytest.mark.parametrize("error", [StorageUnavailable("503"), Throttled("slow down")])
async def test_transient_errors_are_retried_with_backoff(
    error: Exception, sleep, sleeps: list[float]
) -> None:
    store = MemoryStore()
    await store.put("k", b"x")
    flaky = Flaky(store, failures=3, error=error)
    info = await retry_async(lambda: flaky.head("k"), POLICY, sleep=sleep)
    assert info is not None
    assert flaky.calls == 4
    assert sleeps == [1.0, 2.0, 3.0]  # doubles, capped at max_delay_s


@pytest.mark.anyio
async def test_gives_up_after_the_last_attempt(sleep, sleeps: list[float]) -> None:
    flaky = Flaky(MemoryStore(), failures=99, error=Throttled("slow down"))
    with pytest.raises(Throttled):
        await retry_async(lambda: flaky.head("k"), POLICY, sleep=sleep)
    assert flaky.calls == POLICY.attempts
    assert len(sleeps) == POLICY.attempts - 1


@pytest.mark.anyio
@pytest.mark.parametrize("error", [NotFound("k"), PermissionDenied("no")])
async def test_permanent_errors_are_not_retried(
    error: Exception, sleep, sleeps: list[float]
) -> None:
    flaky = Flaky(MemoryStore(), failures=99, error=error)
    with pytest.raises(type(error)):
        await retry_async(lambda: flaky.head("k"), POLICY, sleep=sleep)
    assert flaky.calls == 1
    assert sleeps == []


@pytest.mark.anyio
async def test_unrelated_exceptions_propagate(sleep) -> None:
    async def boom() -> None:
        raise RuntimeError("bug")

    with pytest.raises(RuntimeError):
        await retry_async(boom, POLICY, sleep=sleep)


def test_jitter_stays_within_bounds() -> None:
    policy = RetryPolicy(base_delay_s=1.0, max_delay_s=10.0, jitter=0.25)
    for _ in range(100):
        assert 2.0 <= policy.delay(2) <= 2.5
