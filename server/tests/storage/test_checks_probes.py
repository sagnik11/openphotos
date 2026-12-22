"""The object probes (storage.checks.probes) on MemoryStore and FileStore, with injected faults."""

from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import anyio
import pytest

from openphotos.storage import (
    FileStore,
    InvalidPart,
    MemoryStore,
    ObjectStore,
    PermissionDenied,
    StorageUnavailable,
)
from openphotos.storage.checks import (
    PROBE_PREFIX,
    CheckReport,
    CheckResult,
    Outcome,
    probes,
    run_checks,
)
from openphotos.storage.checks.clock import skew_outcome
from openphotos.storage.types import ByteRange, ObjectInfo, PartRef

pytestmark = pytest.mark.anyio

STEPS = [
    "connectivity",
    "write",
    "read",
    "range_read",
    "list",
    "conditional_write",
    "multipart",
    "delete",
]


async def probe(store: ObjectStore, inspector: Any = None) -> CheckReport:
    return await run_checks(store, inspector, provider="s3", bucket="b")


def statuses(report: CheckReport) -> dict[str, str]:
    return {r.id: r.status for r in report.results}


async def leftovers(store: ObjectStore) -> list[str]:
    return [i.key async for i in store.list("")]


@pytest.fixture(params=["memory", "file"])
def store(request: pytest.FixtureRequest, tmp_path: Path) -> ObjectStore:
    return MemoryStore() if request.param == "memory" else FileStore(tmp_path / "objects")


class TestHappyPath:
    async def test_every_object_step_passes_and_nothing_is_left(self, store: ObjectStore) -> None:
        report = await probe(store)
        got = statuses(report)
        assert {k: got[k] for k in STEPS} == dict.fromkeys(STEPS, "ok")
        assert report.can_save
        assert await leftovers(store) == []

    async def test_steps_have_messages_and_timings(self, store: ObjectStore) -> None:
        report = await probe(store)
        for r in report.results:
            assert r.title
            assert r.message
            assert r.duration_ms >= 0

    async def test_no_inspector_leaves_bucket_checks_unknown_with_a_reason(
        self, store: ObjectStore
    ) -> None:
        report = await probe(store)
        public = report.step("public_access")
        assert public is not None
        assert public.status == "unknown"
        assert public.message

    async def test_probe_objects_use_the_reserved_prefix(self) -> None:
        seen: list[str] = []

        class Spy(MemoryStore):
            async def put(self, key: str, *a: Any, **kw: Any) -> ObjectInfo:
                seen.append(key)
                return await super().put(key, *a, **kw)

        await probe(Spy())
        assert seen
        assert all(k.startswith(PROBE_PREFIX) for k in seen)

    async def test_pre_existing_objects_are_untouched(self) -> None:
        store = MemoryStore()
        await store.put("o/ab/keep", b"photo")
        await probe(store)
        assert await leftovers(store) == ["o/ab/keep"]


class TestFailures:
    async def test_denied_write_fails_connectivity_and_skips_the_rest(self) -> None:
        class ReadOnly(MemoryStore):
            async def put(self, *a: Any, **kw: Any) -> ObjectInfo:
                raise PermissionDenied("S3 put failed (HTTP 403, AccessDenied)")

        report = await probe(ReadOnly())
        got = statuses(report)
        assert got["connectivity"] == "fail"
        assert all(got[s] == "skipped" for s in STEPS[1:])
        assert not report.can_save
        step = report.step("connectivity")
        assert step is not None
        assert step.remediation

    async def test_unreachable_provider_is_a_connectivity_failure(self) -> None:
        class Down(MemoryStore):
            async def put(self, *a: Any, **kw: Any) -> ObjectInfo:
                raise StorageUnavailable("S3 put failed: ClientConnectorError")

        report = await probe(Down())
        step = report.step("connectivity")
        assert step is not None
        assert step.status == "fail"
        assert "could not be reached" in step.message
        assert not report.can_save

    async def test_delete_that_does_nothing_fails_and_is_cleaned_up_best_effort(self) -> None:
        class NoDelete(MemoryStore):
            async def delete(self, keys: Sequence[str]) -> None:
                return None

        report = await probe(NoDelete())
        assert statuses(report)["delete"] == "fail"
        assert not report.can_save

    async def test_missing_list_permission_fails_list_only(self) -> None:
        class NoList(MemoryStore):
            def list(self, prefix: str = "", *, page_size: int = 1000) -> AsyncIterator[ObjectInfo]:
                raise PermissionDenied("S3 list failed (HTTP 403, AccessDenied)")

        report = await probe(NoList())
        got = statuses(report)
        assert got["list"] == "fail"
        assert got["read"] == got["delete"] == "ok"
        step = report.step("list")
        assert step is not None
        assert step.remediation is not None
        assert "list" in step.remediation.lower()

    async def test_wrong_range_bytes_fail(self) -> None:
        class BadRange(MemoryStore):
            async def get(
                self, key: str, *, byte_range: ByteRange | None = None
            ) -> AsyncIterator[bytes]:
                return await super().get(key)  # ignores the range

        assert statuses(await probe(BadRange()))["range_read"] == "fail"

    async def test_corrupted_read_fails(self) -> None:
        class Corrupt(MemoryStore):
            async def get(
                self, key: str, *, byte_range: ByteRange | None = None
            ) -> AsyncIterator[bytes]:
                inner = await super().get(key, byte_range=byte_range)

                async def flip() -> AsyncIterator[bytes]:
                    async for chunk in inner:
                        yield bytes(b ^ 1 for b in chunk)

                return flip()

        assert statuses(await probe(Corrupt()))["read"] == "fail"

    async def test_unexpected_exception_is_reported_not_raised_and_cleans_up(self) -> None:
        class Boom(MemoryStore):
            async def get(self, *a: Any, **kw: Any) -> AsyncIterator[bytes]:
                raise RuntimeError("secret-value-should-not-leak")

        store = Boom()
        report = await probe(store)
        step = report.step("read")
        assert step is not None
        assert step.status == "fail"
        assert "secret-value-should-not-leak" not in step.message
        assert "RuntimeError" in step.message
        assert await leftovers(store) == []

    async def test_failed_multipart_is_aborted(self) -> None:
        class BadPart(MemoryStore):
            aborted = 0

            async def upload_part(self, *a: Any, **kw: Any) -> Any:
                raise PermissionDenied("S3 upload_part failed (HTTP 403, AccessDenied)")

            async def abort_multipart(self, key: str, upload_id: str) -> None:
                BadPart.aborted += 1
                await super().abort_multipart(key, upload_id)

        store = BadPart()
        report = await probe(store)
        assert statuses(report)["multipart"] == "fail"
        assert BadPart.aborted == 1
        assert not store._uploads  # noqa: SLF001

    async def test_multipart_sends_three_parts_cut_like_an_upload(self) -> None:
        sizes: list[int] = []

        class Spy(MemoryStore):
            async def upload_part(
                self, key: str, upload_id: str, part_number: int, body: bytes
            ) -> PartRef:
                sizes.append(len(body))
                return await super().upload_part(key, upload_id, part_number, body)

        assert statuses(await probe(Spy()))["multipart"] == "ok"
        assert sizes == [5 * 1024**2, 5 * 1024**2, 64]

    async def test_a_provider_that_refuses_the_parts_fails_with_its_code(self) -> None:
        class Refuses(MemoryStore):
            async def complete_multipart(self, *a: Any, **kw: Any) -> ObjectInfo:
                raise InvalidPart("S3 complete_multipart failed (HTTP 400, InvalidPart)")

        store = Refuses()
        report = await probe(store)
        step = report.step("multipart")
        assert step is not None
        assert step.status == "fail" and "InvalidPart" in step.message
        assert not report.can_save
        assert not store._uploads  # noqa: SLF001

    async def test_a_slow_connection_warns_and_is_cleaned_up(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        class Slow(MemoryStore):
            async def upload_part(self, *a: Any, **kw: Any) -> Any:
                await anyio.sleep(60)

        monkeypatch.setattr(probes, "MULTIPART_TIMEOUT_S", 0.05)
        store = Slow()
        report = await probe(store)
        assert statuses(report)["multipart"] == "warn"
        assert report.can_save
        assert not store._uploads  # noqa: SLF001


class TestConditionalWrite:
    async def test_provider_that_ignores_if_absent_warns_but_does_not_block(self) -> None:
        class Ignores(MemoryStore):
            async def put(self, key: str, body: Any, **kw: Any) -> ObjectInfo:
                kw["if_absent"] = False
                return await super().put(key, body, **kw)

        report = await probe(Ignores())
        assert statuses(report)["conditional_write"] == "warn"
        assert report.can_save

    async def test_unsupported_conditional_write_warns(self) -> None:
        from openphotos.storage import NotSupported

        class Unsupported(MemoryStore):
            async def put(self, key: str, body: Any, **kw: Any) -> ObjectInfo:
                if kw.get("if_absent"):
                    raise NotSupported("no conditional writes")
                return await super().put(key, body, **kw)

        assert statuses(await probe(Unsupported()))["conditional_write"] == "warn"


class FakeInspector:
    def __init__(self, results: list[CheckResult], anonymous: bool | None) -> None:
        self.results = results
        self.anonymous = anonymous
        self.asked_about: list[str] = []

    async def bucket_checks(self) -> list[CheckResult]:
        return self.results

    async def anonymous_read(self, key: str) -> bool | None:
        self.asked_about.append(key)
        return self.anonymous


def result(step: str, status: str, message: str = "m") -> CheckResult:
    return CheckResult.of(step, step, Outcome(status, message))  # type: ignore[arg-type]


class TestInspector:
    async def test_anonymous_read_of_the_probe_is_a_blocking_public_access_failure(self) -> None:
        store = MemoryStore()
        inspector = FakeInspector([result("public_access", "ok")], anonymous=True)
        report = await probe(store, inspector)
        step = report.step("public_access")
        assert step is not None
        assert step.status == "fail"
        assert step.details["anonymous_read"] is True
        assert not report.can_save
        assert inspector.asked_about
        assert inspector.asked_about[0].startswith(PROBE_PREFIX)
        assert await leftovers(store) == []  # the anonymous probe object is removed too

    async def test_provider_api_reporting_public_blocks_even_if_anonymous_read_is_refused(
        self,
    ) -> None:
        inspector = FakeInspector([result("public_access", "fail")], anonymous=False)
        assert not (await probe(MemoryStore(), inspector)).can_save

    async def test_unknown_settings_with_refused_anonymous_read_is_ok_with_the_reason(
        self,
    ) -> None:
        inspector = FakeInspector(
            [result("public_access", "unknown", "cannot read the bucket policy")], anonymous=False
        )
        step = (await probe(MemoryStore(), inspector)).step("public_access")
        assert step is not None
        assert step.status == "ok"
        assert "cannot read the bucket policy" in step.message

    async def test_unknown_stays_unknown_when_the_anonymous_probe_cannot_run(self) -> None:
        inspector = FakeInspector([result("public_access", "unknown")], anonymous=None)
        step = (await probe(MemoryStore(), inspector)).step("public_access")
        assert step is not None
        assert step.status == "unknown"

    async def test_warnings_and_unknowns_do_not_block_saving(self) -> None:
        inspector = FakeInspector(
            [
                result("public_access", "ok"),
                result("versioning", "warn"),
                result("lifecycle", "unknown"),
                result("abort_multipart", "warn"),
                result("egress", "info"),
            ],
            anonymous=False,
        )
        report = await probe(MemoryStore(), inspector)
        assert report.can_save
        assert report.overall == "warn"
        assert report.counts["warn"] == 2

    async def test_inspector_checks_are_skipped_when_the_bucket_is_unreachable(self) -> None:
        class Down(MemoryStore):
            async def put(self, *a: Any, **kw: Any) -> ObjectInfo:
                raise StorageUnavailable("down")

        inspector = FakeInspector([result("versioning", "ok")], anonymous=False)
        report = await probe(Down(), inspector)
        assert statuses(report)["versioning"] == "skipped"
        assert not inspector.asked_about

    async def test_results_come_back_in_a_stable_order(self) -> None:
        inspector = FakeInspector(
            [result("egress", "info"), result("versioning", "ok"), result("public_access", "ok")],
            anonymous=False,
        )
        ids = [r.id for r in (await probe(MemoryStore(), inspector)).results]
        assert ids.index("delete") < ids.index("public_access") < ids.index("versioning")
        assert ids[-1] == "egress"


class TestReport:
    async def test_json_round_trip(self) -> None:
        report = await probe(MemoryStore())
        again = CheckReport.from_json(report.to_json())
        assert again == report

    def test_clock_skew_thresholds(self) -> None:
        now = datetime(2026, 12, 21, tzinfo=UTC)
        assert skew_outcome(now, now - timedelta(seconds=30)).status == "ok"
        late = skew_outcome(now, now - timedelta(minutes=6))
        assert late.status == "warn"
        assert late.remediation
        assert skew_outcome(now, now + timedelta(minutes=6)).status == "warn"
