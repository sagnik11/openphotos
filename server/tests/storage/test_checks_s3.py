"""S3 bucket inspection (public access, versioning, lifecycle, clock) against moto."""

import json
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
import pytest
from botocore.config import Config as BotoConfig
from botocore.exceptions import ClientError
from pydantic import SecretStr
from test_s3store import MOTO_KEY, MOTO_SECRET, moto_endpoint  # noqa: F401

from openphotos.storage import S3Config, S3Store
from openphotos.storage.checks import CheckReport, run_checks
from openphotos.storage.checks.s3 import (
    S3Inspector,
    analyze_lifecycle,
    public_acl_grants,
    rule_prefix,
)

pytestmark = pytest.mark.anyio


@pytest.fixture
def s3(moto_endpoint: str) -> Any:  # noqa: F811
    client = boto3.client(
        "s3",
        endpoint_url=moto_endpoint,
        region_name="us-east-1",
        aws_access_key_id=MOTO_KEY,
        aws_secret_access_key=MOTO_SECRET,
        config=BotoConfig(s3={"addressing_style": "path"}),
    )
    client.bucket_name = f"chk-{uuid.uuid4().hex[:12]}"  # pyright: ignore[reportAttributeAccessIssue]
    client.create_bucket(Bucket=client.bucket_name)
    return client


@pytest.fixture
def make_store(moto_endpoint: str, s3: Any) -> Callable[..., S3Store]:  # noqa: F811
    def make(prefix: str = "") -> S3Store:
        return S3Store(
            S3Config(
                bucket=s3.bucket_name,
                prefix=prefix,
                endpoint_url=moto_endpoint,
                region="us-east-1",
                access_key_id=SecretStr(MOTO_KEY),
                secret_access_key=SecretStr(MOTO_SECRET),
                path_style=True,
            )
        )

    return make


@pytest.fixture
async def store(make_store: Callable[..., S3Store]) -> AsyncIterator[S3Store]:
    async with make_store() as s:
        yield s


async def check(
    store: S3Store, *, anonymous: bool = False, clock: Callable[[], datetime] | None = None
) -> CheckReport:
    kwargs: dict[str, Any] = {"anonymous_probe": anonymous}
    if clock:
        kwargs["clock"] = clock
    return await run_checks(
        store, S3Inspector(store, **kwargs), provider="s3", bucket=store.config.bucket
    )


def status(report: CheckReport, step: str) -> str:
    result = report.step(step)
    assert result is not None
    return result.status


class TestCleanBucket:
    async def test_object_probes_and_defaults(self, store: S3Store) -> None:
        report = await check(store)
        for step in (
            "connectivity",
            "write",
            "read",
            "range_read",
            "list",
            "conditional_write",
            "multipart",
            "delete",
        ):
            assert status(report, step) == "ok", step
        assert status(report, "public_access") == "ok"
        assert status(report, "versioning") == "ok"
        assert status(report, "lifecycle") == "ok"
        assert status(report, "clock_skew") == "ok"
        assert status(report, "egress") == "info"
        assert report.can_save
        assert [o async for o in store.list("")] == []

    async def test_missing_abort_rule_is_a_warning_with_a_suggested_rule(
        self, store: S3Store
    ) -> None:
        step = (await check(store)).step("abort_multipart")
        assert step is not None
        assert step.status == "warn"
        assert step.details["suggested_rule"]["AbortIncompleteMultipartUpload"]
        assert step.remediation

    async def test_abort_rule_satisfies_the_check(self, store: S3Store, s3: Any) -> None:
        s3.put_bucket_lifecycle_configuration(
            Bucket=s3.bucket_name,
            LifecycleConfiguration={
                "Rules": [
                    {
                        "ID": "mpu",
                        "Status": "Enabled",
                        "Filter": {"Prefix": ""},
                        "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 7},
                    }
                ]
            },
        )
        report = await check(store)
        assert status(report, "abort_multipart") == "ok"
        assert status(report, "lifecycle") == "ok"


class TestPublicAccess:
    async def test_public_read_acl_is_a_blocking_failure(self, store: S3Store, s3: Any) -> None:
        s3.put_bucket_acl(Bucket=s3.bucket_name, ACL="public-read")
        report = await check(store)
        step = report.step("public_access")
        assert step is not None
        assert step.status == "fail"
        assert "ACL" in step.message
        assert step.remediation
        assert not report.can_save

    async def test_public_bucket_policy_is_a_blocking_failure(
        self, store: S3Store, s3: Any
    ) -> None:
        policy = {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Effect": "Allow",
                    "Principal": "*",
                    "Action": "s3:GetObject",
                    "Resource": f"arn:aws:s3:::{s3.bucket_name}/*",
                }
            ],
        }
        s3.put_bucket_policy(Bucket=s3.bucket_name, Policy=json.dumps(policy))
        report = await check(store)
        assert status(report, "public_access") == "fail"
        assert not report.can_save

    async def test_anonymous_read_is_caught_even_without_inspection_rights(
        self, store: S3Store, s3: Any
    ) -> None:
        policy = {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Effect": "Allow",
                    "Principal": "*",
                    "Action": "s3:GetObject",
                    "Resource": f"arn:aws:s3:::{s3.bucket_name}/*",
                }
            ],
        }
        s3.put_bucket_policy(Bucket=s3.bucket_name, Policy=json.dumps(policy))
        TestUnknown.deny(
            store,
            "AccessDenied",
            403,
            "get_public_access_block",
            "get_bucket_policy_status",
            "get_bucket_acl",
        )
        report = await check(store, anonymous=True)
        step = report.step("public_access")
        assert step is not None
        assert step.status == "fail"
        assert step.details["anonymous_read"] is True
        assert not report.can_save
        assert [o async for o in store.list("")] == []

    async def test_private_bucket_refuses_the_anonymous_read(self, store: S3Store) -> None:
        step = (await check(store, anonymous=True)).step("public_access")
        assert step is not None
        assert step.status == "ok"
        assert step.details["anonymous_read"] is False

    async def test_block_public_access_fully_on_is_ok(self, store: S3Store, s3: Any) -> None:
        s3.put_public_access_block(
            Bucket=s3.bucket_name,
            PublicAccessBlockConfiguration={
                "BlockPublicAcls": True,
                "IgnorePublicAcls": True,
                "BlockPublicPolicy": True,
                "RestrictPublicBuckets": True,
            },
        )
        step = (await check(store)).step("public_access")
        assert step is not None
        assert step.status == "ok"
        assert step.details["all_blocks_on"] is True

    async def test_acl_grants_are_ignored_when_public_acls_are_ignored(
        self, store: S3Store, s3: Any
    ) -> None:
        s3.put_bucket_acl(Bucket=s3.bucket_name, ACL="public-read")
        s3.put_public_access_block(
            Bucket=s3.bucket_name,
            PublicAccessBlockConfiguration={
                "BlockPublicAcls": False,
                "IgnorePublicAcls": True,
                "BlockPublicPolicy": False,
                "RestrictPublicBuckets": False,
            },
        )
        assert status(await check(store), "public_access") == "ok"


class TestVersioningAndLifecycle:
    async def test_versioning_enabled_warns_without_blocking(self, store: S3Store, s3: Any) -> None:
        s3.put_bucket_versioning(
            Bucket=s3.bucket_name, VersioningConfiguration={"Status": "Enabled"}
        )
        report = await check(store)
        step = report.step("versioning")
        assert step is not None
        assert step.status == "warn"
        assert "face data" in step.message
        assert report.can_save

    async def test_versioning_suspended_is_info(self, store: S3Store, s3: Any) -> None:
        s3.put_bucket_versioning(
            Bucket=s3.bucket_name, VersioningConfiguration={"Status": "Enabled"}
        )
        s3.put_bucket_versioning(
            Bucket=s3.bucket_name, VersioningConfiguration={"Status": "Suspended"}
        )
        assert status(await check(store), "versioning") == "info"

    async def test_expiration_rule_over_originals_warns(self, store: S3Store, s3: Any) -> None:
        s3.put_bucket_lifecycle_configuration(
            Bucket=s3.bucket_name,
            LifecycleConfiguration={
                "Rules": [
                    {
                        "ID": "expire-old",
                        "Status": "Enabled",
                        "Filter": {"Prefix": "o/"},
                        "Expiration": {"Days": 30},
                    }
                ]
            },
        )
        report = await check(store)
        step = report.step("lifecycle")
        assert step is not None
        assert step.status == "warn"
        assert "expire-old" in step.message
        assert report.can_save

    async def test_rule_on_an_unrelated_prefix_is_fine(self, store: S3Store, s3: Any) -> None:
        s3.put_bucket_lifecycle_configuration(
            Bucket=s3.bucket_name,
            LifecycleConfiguration={
                "Rules": [
                    {
                        "ID": "logs",
                        "Status": "Enabled",
                        "Filter": {"Prefix": "logs/"},
                        "Expiration": {"Days": 1},
                    }
                ]
            },
        )
        assert status(await check(store), "lifecycle") == "ok"

    async def test_rules_are_judged_under_the_configured_key_prefix(
        self, make_store: Callable[..., S3Store], s3: Any
    ) -> None:
        s3.put_bucket_lifecycle_configuration(
            Bucket=s3.bucket_name,
            LifecycleConfiguration={
                "Rules": [
                    {
                        "ID": "mine",
                        "Status": "Enabled",
                        "Filter": {"Prefix": "photos/o/"},
                        "Expiration": {"Days": 1},
                    }
                ]
            },
        )
        async with make_store("photos") as inside, make_store("other") as outside:
            assert status(await check(inside), "lifecycle") == "warn"
            assert status(await check(outside), "lifecycle") == "ok"


class TestUnknown:
    """Checks the key may not run are ``unknown`` with an explanation, never a failure."""

    @staticmethod
    def deny(store: S3Store, code: str, http: int, *methods: str) -> None:
        real = store.raw_client

        class Proxy:
            def __init__(self, inner: Any) -> None:
                self.inner = inner

            def __getattr__(self, name: str) -> Any:
                if name in methods:

                    async def refuse(**kwargs: Any) -> Any:
                        raise ClientError(
                            {
                                "Error": {"Code": code, "Message": "no"},
                                "ResponseMetadata": {"HTTPStatusCode": http},
                            },
                            name,
                        )

                    return refuse
                return getattr(self.inner, name)

        async def patched() -> Any:
            return Proxy(await real())

        store.raw_client = patched  # type: ignore[method-assign]

    async def test_denied_inspection_calls_are_unknown_not_failures(self, store: S3Store) -> None:
        self.deny(
            store,
            "AccessDenied",
            403,
            "get_public_access_block",
            "get_bucket_policy_status",
            "get_bucket_acl",
            "get_bucket_versioning",
            "get_bucket_lifecycle_configuration",
            "head_bucket",
        )
        report = await check(store)
        for step in ("public_access", "versioning", "lifecycle", "abort_multipart"):
            result = report.step(step)
            assert result is not None
            assert result.status == "unknown", step
            assert result.message
        assert report.can_save
        versioning = report.step("versioning")
        assert versioning is not None
        assert versioning.remediation is not None
        assert "s3:GetBucketVersioning" in versioning.remediation

    async def test_unimplemented_provider_apis_are_unknown(self, store: S3Store) -> None:
        self.deny(store, "NotImplemented", 501, "get_bucket_versioning", "get_bucket_acl")
        report = await check(store)
        assert status(report, "versioning") == "unknown"
        assert "does not offer" in (report.step("versioning") or object).message  # type: ignore[union-attr]
        assert report.can_save

    async def test_denied_public_access_but_refused_anonymous_read_is_ok_with_a_note(
        self, store: S3Store
    ) -> None:
        self.deny(
            store,
            "AccessDenied",
            403,
            "get_public_access_block",
            "get_bucket_policy_status",
            "get_bucket_acl",
        )

        async def refuse(_: str) -> bool | None:
            return False

        inspector = S3Inspector(store, anonymous_probe=True)
        inspector.anonymous_read = refuse  # type: ignore[method-assign]
        report = await run_checks(store, inspector, provider="s3", bucket="b")
        step = report.step("public_access")
        assert step is not None
        assert step.status == "ok"
        assert "could not be inspected" in step.message


class TestClock:
    async def test_skewed_clock_warns(self, store: S3Store) -> None:
        later = lambda: datetime.now(UTC) + timedelta(minutes=10)  # noqa: E731
        report = await check(store, clock=later)
        step = report.step("clock_skew")
        assert step is not None
        assert step.status == "warn"
        assert step.details["skew_seconds"] > 500


class TestPureAnalysis:
    def test_rule_prefix_forms(self) -> None:
        assert rule_prefix({"Prefix": "a/"}) == "a/"
        assert rule_prefix({"Filter": {"Prefix": "b/"}}) == "b/"
        assert rule_prefix({"Filter": {}}) == ""
        assert rule_prefix({"Filter": {"And": {"Prefix": "c/", "Tags": [{"Key": "k"}]}}}) is None
        assert rule_prefix({"Filter": {"Tag": {"Key": "k", "Value": "v"}}}) is None

    def test_transitions_warn_and_tagged_rules_are_ignored(self) -> None:
        risks, abort = analyze_lifecycle(
            [
                {
                    "ID": "cold",
                    "Status": "Enabled",
                    "Filter": {},
                    "Transitions": [{"Days": 30, "StorageClass": "GLACIER"}],
                },
                {
                    "ID": "tagged",
                    "Status": "Enabled",
                    "Filter": {"Tag": {"Key": "k", "Value": "v"}},
                    "Expiration": {"Days": 1},
                },
                {
                    "ID": "off",
                    "Status": "Disabled",
                    "Filter": {},
                    "Expiration": {"Days": 1},
                },
                {
                    "ID": "markers",
                    "Status": "Enabled",
                    "Filter": {},
                    "Expiration": {"ExpiredObjectDeleteMarker": True},
                },
            ],
            "",
        )
        assert len(risks) == 1
        assert "GLACIER" in risks[0]
        assert not abort

    def test_public_acl_grants(self) -> None:
        acl = {
            "Grants": [
                {
                    "Grantee": {"URI": "http://acs.amazonaws.com/groups/global/AllUsers"},
                    "Permission": "READ",
                },
                {
                    "Grantee": {"URI": "http://acs.amazonaws.com/groups/global/AllUsers"},
                    "Permission": "READ_ACP",
                },
                {
                    "Grantee": {"URI": "http://acs.amazonaws.com/groups/global/AuthenticatedUsers"},
                    "Permission": "FULL_CONTROL",
                },
                {"Grantee": {"ID": "owner"}, "Permission": "FULL_CONTROL"},
            ]
        }
        assert len(public_acl_grants(acl)) == 2
