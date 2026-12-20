"""GCS bucket inspection against the in-process MiniGCS (bucket metadata and IAM policy)."""

from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest
from mini_gcs import BUCKET, MiniGCS

from openphotos.storage import GCSConfig, GCSStore, RetryPolicy
from openphotos.storage.checks import CheckReport, run_checks
from openphotos.storage.checks.gcs import GCSInspector, analyze_lifecycle, public_bindings

pytestmark = pytest.mark.anyio

FAST = RetryPolicy(attempts=2, base_delay_s=0.0, max_delay_s=0.0, jitter=0.0)


@pytest.fixture
def gcs() -> Iterator[MiniGCS]:
    with MiniGCS() as server:
        yield server


@pytest.fixture
async def store(gcs: MiniGCS) -> AsyncIterator[GCSStore]:
    async with GCSStore(GCSConfig(bucket=BUCKET, endpoint_url=gcs.url), retry_policy=FAST) as s:
        yield s


async def check(store: GCSStore) -> CheckReport:
    return await run_checks(store, GCSInspector(store), provider="gcs", bucket=BUCKET)


def status(report: CheckReport, step: str) -> str:
    result = report.step(step)
    assert result is not None
    return result.status


class TestCleanBucket:
    async def test_everything_passes_or_advises(self, store: GCSStore) -> None:
        report = await check(store)
        for step in ("connectivity", "write", "read", "range_read", "list", "multipart", "delete"):
            assert status(report, step) == "ok", step
        assert status(report, "public_access") == "ok"
        assert status(report, "versioning") == "ok"
        assert status(report, "lifecycle") == "ok"
        assert status(report, "clock_skew") == "ok"
        egress = report.step("egress")
        assert egress is not None
        assert egress.status == "info"
        assert report.can_save
        assert [o async for o in store.list("")] == []

    async def test_missing_cleanup_rule_warns_with_a_suggested_rule(self, store: GCSStore) -> None:
        step = (await check(store)).step("abort_multipart")
        assert step is not None
        assert step.status == "warn"
        assert step.details["suggested_rule"]["condition"]["matchesPrefix"] == ["!mpu/"]

    async def test_cleanup_rule_for_the_multipart_area_satisfies_it(
        self, gcs: MiniGCS, store: GCSStore
    ) -> None:
        gcs.bucket_metadata["lifecycle"] = {
            "rule": [
                {
                    "action": {"type": "Delete"},
                    "condition": {"age": 1, "matchesPrefix": ["!mpu/"]},
                }
            ]
        }
        report = await check(store)
        assert status(report, "abort_multipart") == "ok"
        assert status(report, "lifecycle") == "ok"  # it does not touch photos


class TestPublicAccess:
    @pytest.mark.parametrize("member", ["allUsers", "allAuthenticatedUsers"])
    async def test_public_iam_binding_blocks_saving(
        self, gcs: MiniGCS, store: GCSStore, member: str
    ) -> None:
        gcs.iam_policy = {"bindings": [{"role": "roles/storage.objectViewer", "members": [member]}]}
        report = await check(store)
        step = report.step("public_access")
        assert step is not None
        assert step.status == "fail"
        assert member in step.message
        assert step.remediation
        assert not report.can_save

    async def test_public_access_prevention_enforced_is_ok(
        self, gcs: MiniGCS, store: GCSStore
    ) -> None:
        gcs.bucket_metadata["iamConfiguration"] = {"publicAccessPrevention": "enforced"}
        step = (await check(store)).step("public_access")
        assert step is not None
        assert step.status == "ok"
        assert "enforced" in step.message

    async def test_private_bindings_are_fine(self, gcs: MiniGCS, store: GCSStore) -> None:
        gcs.iam_policy = {
            "bindings": [
                {
                    "role": "roles/storage.objectAdmin",
                    "members": ["serviceAccount:openphotos@p.iam.gserviceaccount.com"],
                }
            ]
        }
        assert status(await check(store), "public_access") == "ok"


class TestSettings:
    async def test_versioning_on_warns_without_blocking(
        self, gcs: MiniGCS, store: GCSStore
    ) -> None:
        gcs.bucket_metadata["versioning"] = {"enabled": True}
        report = await check(store)
        assert status(report, "versioning") == "warn"
        assert report.can_save

    async def test_delete_rule_over_the_whole_bucket_warns(
        self, gcs: MiniGCS, store: GCSStore
    ) -> None:
        gcs.bucket_metadata["lifecycle"] = {
            "rule": [{"action": {"type": "Delete"}, "condition": {"age": 30}}]
        }
        step = (await check(store)).step("lifecycle")
        assert step is not None
        assert step.status == "warn"
        assert "whole bucket" in step.message

    async def test_colder_storage_class_rule_warns(self, gcs: MiniGCS, store: GCSStore) -> None:
        gcs.bucket_metadata["lifecycle"] = {
            "rule": [
                {
                    "action": {"type": "SetStorageClass", "storageClass": "ARCHIVE"},
                    "condition": {"age": 30, "matchesPrefix": ["o/"]},
                }
            ]
        }
        step = (await check(store)).step("lifecycle")
        assert step is not None
        assert step.status == "warn"
        assert "ARCHIVE" in step.message

    async def test_egress_note_names_the_location(self, store: GCSStore) -> None:
        step = (await check(store)).step("egress")
        assert step is not None
        assert step.details["location"] == "EUROPE-WEST1"


class TestUnknown:
    async def test_denied_bucket_api_is_unknown_not_a_failure(
        self, gcs: MiniGCS, store: GCSStore
    ) -> None:
        gcs.deny_bucket_api = True
        report = await check(store)
        for step in ("public_access", "versioning", "lifecycle", "abort_multipart"):
            result = report.step(step)
            assert result is not None
            assert result.status == "unknown", step
            assert result.remediation
        assert status(report, "clock_skew") == "unknown"
        assert report.can_save
        assert status(report, "write") == "ok"


class TestPureAnalysis:
    def test_public_bindings(self) -> None:
        policy: dict[str, Any] = {
            "bindings": [
                {"role": "roles/storage.objectViewer", "members": ["allUsers", "user:a@b.c"]},
                {"role": "roles/storage.objectAdmin", "members": ["serviceAccount:x"]},
            ]
        }
        assert len(public_bindings(policy)) == 1

    def test_noncurrent_only_and_unrelated_rules_are_not_risks(self) -> None:
        risks, cleanup = analyze_lifecycle(
            [
                {"action": {"type": "Delete"}, "condition": {"isLive": False, "age": 7}},
                {"action": {"type": "Delete"}, "condition": {"numNewerVersions": 3}},
                {
                    "action": {"type": "Delete"},
                    "condition": {"age": 1, "matchesPrefix": ["tiles/"]},
                },
                {"action": {"type": "AbortIncompleteMultipartUpload"}, "condition": {"age": 7}},
            ],
            "",
        )
        assert risks == []
        assert cleanup

    def test_prefix_scoping(self) -> None:
        rules = [
            {
                "action": {"type": "Delete"},
                "condition": {"age": 1, "matchesPrefix": ["photos/d/"]},
            }
        ]
        assert len(analyze_lifecycle(rules, "photos/")[0]) == 1
        assert analyze_lifecycle(rules, "other/")[0] == []
