"""Object probes: the part of the connection check that works on any ``ObjectStore``.

The probes write a small object under the reserved prefix ``meta/probe/`` and always remove it,
whatever happens. They need nothing but the ``ObjectStore`` interface, so they run the same on
S3, GCS and the test stores. Provider-specific bucket inspection (public access, versioning,
lifecycle rules, clock, region) is delegated to an optional ``BucketInspector``.

Steps, in order (a step that cannot run because an earlier one failed is ``skipped``):

``connectivity``       put of the probe object: reachability, authentication, write permission
``write``              head of the probe object: it exists with the expected size
``read``               full read returns the bytes written
``range_read``         a byte-range read returns the right slice
``list``               listing the probe prefix finds the object
``conditional_write``  ``if_absent`` refuses to overwrite (``warn`` if the provider ignores it)
``multipart``          a multipart upload of three parts, cut the way uploads are, completes
``delete``             delete removes the object
then the inspector's checks, then ``public_access`` merged with an anonymous read of the probe.
"""

import contextlib
import logging
import secrets
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Protocol

import anyio

from openphotos.storage.checks.report import CheckReport, CheckResult, Outcome
from openphotos.storage.errors import (
    InvalidRange,
    NotFound,
    NotSupported,
    PermissionDenied,
    PreconditionFailed,
    StorageError,
    StorageUnavailable,
)
from openphotos.storage.protocol import ObjectStore
from openphotos.storage.types import ByteRange

log = logging.getLogger("openphotos.storage.checks")

PROBE_PREFIX = "meta/probe/"

#: The multipart step sends two parts of S3's minimum size and a small last one. Three is the
#: fewest that shows whether the provider takes parts the way uploads are cut (Cloudflare R2 wants
#: equal ones). A slow connection must not fail the whole check, so the step has its own limit.
MULTIPART_PART = 5 * 1024 * 1024
MULTIPART_TIMEOUT_S = 40.0

TITLES = {
    "connectivity": "Connectivity, authentication and write",
    "write": "Stored object",
    "read": "Read",
    "range_read": "Range read",
    "list": "List permission",
    "conditional_write": "Conditional write (create only)",
    "multipart": "Multipart upload",
    "delete": "Delete",
    "public_access": "Public access",
    "versioning": "Versioning",
    "lifecycle": "Lifecycle rules",
    "abort_multipart": "Abort incomplete multipart uploads",
    "clock_skew": "Clock skew",
    "egress": "Region and egress costs",
}


#: What to grant when a provider denies one step. Names are for S3 and GCS respectively.
DENIED_HINTS = {
    "write": "Grant read access (s3:GetObject, or storage.objects.get on GCS) to this key.",
    "read": "Grant read access (s3:GetObject, or storage.objects.get on GCS) to this key.",
    "range_read": "Grant read access (s3:GetObject, or storage.objects.get on GCS) to this key.",
    "list": "Grant list permission (s3:ListBucket, or storage.objects.list on GCS) to this key.",
    "conditional_write": "Grant write access (s3:PutObject, or storage.objects.create on GCS).",
    "multipart": "Grant multipart permissions (s3:PutObject and s3:AbortMultipartUpload, or "
    "storage.objects.create and storage.objects.delete on GCS) to this key.",
    "delete": "Grant delete permission (s3:DeleteObject, or storage.objects.delete on GCS) "
    "to this key.",
}


class BucketInspector(Protocol):
    """Provider-specific bucket inspection. Never raises; checks it may not run say ``unknown``."""

    async def bucket_checks(self) -> list[CheckResult]:
        """Results for ``public_access``, ``versioning``, ``lifecycle``, ``abort_multipart``,
        ``clock_skew`` and ``egress`` (any subset)."""
        ...

    async def anonymous_read(self, key: str) -> bool | None:
        """Whether an unauthenticated request can read ``key``; ``None`` if it cannot be tried."""
        ...


Step = Callable[[], Awaitable[Outcome]]


def _no_conditional(message: str) -> Outcome:
    return Outcome(
        "warn",
        f"{message} Two writers could overwrite each other's objects.",
        "This is safe for a single server, which is the supported setup. Do not point two "
        "OpenPhotos instances at the same bucket.",
    )


def _fail(exc: BaseException, *, denied: str, generic: str) -> Outcome:
    """Turn a storage failure into a ``fail`` outcome. Adapter messages carry no secrets."""
    if isinstance(exc, PermissionDenied):
        return Outcome("fail", f"{generic}: the provider denied the request.", denied)
    if isinstance(exc, StorageUnavailable):
        return Outcome(
            "fail",
            f"{generic}: the provider could not be reached or kept failing ({exc}).",
            "Check the endpoint URL and region, that this server has network access to the "
            "provider, and try again.",
        )
    if isinstance(exc, StorageError):
        return Outcome("fail", f"{generic}: {exc}", "Check the bucket name, region and endpoint.")
    return Outcome(
        "fail",
        f"{generic}: unexpected {type(exc).__name__}.",
        "Check the server log for this error and report it if it persists.",
    )


class _Runner:
    def __init__(self, store: ObjectStore, inspector: BucketInspector | None) -> None:
        self.store = store
        self.inspector = inspector
        token = secrets.token_hex(8)
        self.key = f"{PROBE_PREFIX}{token}"
        self.cond_key = f"{PROBE_PREFIX}{token}-cond"
        self.mp_key = f"{PROBE_PREFIX}{token}-mp"
        self.body = secrets.token_bytes(64)
        self.results: dict[str, CheckResult] = {}
        self.pending_upload: str | None = None

    async def step(self, step_id: str, fn: Step, *, skip_reason: str | None = None) -> bool:
        """Run one step; returns True when it did not fail."""
        title = TITLES[step_id]
        if skip_reason is not None:
            outcome = Outcome("skipped", skip_reason)
            self.results[step_id] = CheckResult.of(step_id, title, outcome)
            return False
        started = time.monotonic()
        try:
            outcome = await fn()
        except Exception as exc:  # a probe never raises; it reports
            if not isinstance(exc, StorageError):
                log.warning("probe %s failed unexpectedly: %s", step_id, type(exc).__name__)
            outcome = _fail(
                exc,
                denied=DENIED_HINTS.get(step_id, "Grant this key the missing permission")
                + " See server/README.md, Connecting your bucket.",
                generic=f"{title} failed",
            )
        elapsed = int((time.monotonic() - started) * 1000)
        self.results[step_id] = CheckResult.of(step_id, title, outcome, elapsed)
        return outcome.status != "fail"

    # -- the steps ---------------------------------------------------------------------------

    async def connectivity(self) -> Outcome:
        try:
            await self.store.put(self.key, self.body, content_type="application/octet-stream")
        except PermissionDenied:
            return Outcome(
                "fail",
                "The provider rejected the credentials, or they may not write to this bucket.",
                "Check the access key, secret and bucket name. The key needs read, write, delete "
                "and list permission on this bucket (server/README.md, Connecting your bucket).",
            )
        except NotFound:
            return Outcome(
                "fail",
                "The bucket could not be found.",
                "Check the bucket name, region and endpoint URL.",
            )
        return Outcome("ok", "The bucket is reachable and accepted a write with these credentials.")

    async def write(self) -> Outcome:
        info = await self.store.head(self.key)
        if info is None:
            return Outcome(
                "fail",
                "The probe object was accepted but cannot be found afterwards.",
                "The provider may be eventually consistent or acknowledging writes it does not "
                "keep. OpenPhotos needs read-after-write consistency.",
            )
        if info.size != len(self.body):
            return Outcome(
                "fail",
                f"The stored object is {info.size} bytes, expected {len(self.body)}.",
                "The provider altered the object. Try another endpoint or provider.",
            )
        return Outcome("ok", f"The probe object is stored ({info.size} bytes).")

    async def read(self) -> Outcome:
        data = b"".join([chunk async for chunk in await self.store.get(self.key)])
        if data != self.body:
            return Outcome(
                "fail",
                "The bytes read back differ from the bytes written.",
                "The provider or a proxy in front of it is altering objects. Do not use this "
                "bucket until that is fixed.",
            )
        return Outcome("ok", "The object reads back byte for byte.")

    async def range_read(self) -> Outcome:
        try:
            data = b"".join(
                [
                    chunk
                    async for chunk in await self.store.get(self.key, byte_range=ByteRange(8, 23))
                ]
            )
        except InvalidRange:
            return Outcome(
                "fail",
                "The provider refused a valid byte-range request.",
                "OpenPhotos reads photos with range requests. Use a provider that supports "
                "HTTP Range on GET.",
            )
        if data != self.body[8:24]:
            return Outcome(
                "fail",
                "A byte-range read returned the wrong bytes.",
                "The provider or a proxy mishandles Range requests. Use a provider that "
                "supports HTTP Range on GET.",
            )
        return Outcome("ok", "Byte-range reads return the requested slice.")

    async def list_(self) -> Outcome:
        keys = [info.key async for info in self.store.list(PROBE_PREFIX, page_size=100)]
        if self.key not in keys:
            return Outcome(
                "fail",
                "Listing the bucket did not show the probe object.",
                "OpenPhotos checks the bucket against its database with listings. Grant list "
                "permission (s3:ListBucket, or storage.objects.list on GCS) and make sure "
                "listings are consistent.",
            )
        return Outcome("ok", "The key can list objects in this bucket.")

    async def conditional_write(self) -> Outcome:
        try:
            await self.store.put(self.cond_key, b"first", if_absent=True)
            await self.store.put(self.cond_key, b"second", if_absent=True)
        except PreconditionFailed:
            return Outcome("ok", "Create-only writes refuse to overwrite an existing object.")
        except NotSupported:
            return _no_conditional("The provider does not support conditional writes.")
        return _no_conditional("The provider overwrote an object with a create-only write.")

    async def multipart(self) -> Outcome:
        try:
            upload_id = await self.store.create_multipart(self.mp_key)
        except NotSupported:
            return Outcome(
                "warn",
                "The provider does not support multipart uploads.",
                "Large videos and RAW files cannot be uploaded without multipart support.",
            )
        self.pending_upload = upload_id
        full = secrets.token_bytes(MULTIPART_PART)
        bodies = [full, full, self.body]
        expected = sum(map(len, bodies))
        try:
            with anyio.fail_after(MULTIPART_TIMEOUT_S):
                parts = [
                    await self.store.upload_part(self.mp_key, upload_id, n, body)
                    for n, body in enumerate(bodies, start=1)
                ]
                info = await self.store.complete_multipart(self.mp_key, upload_id, parts)
        except TimeoutError:
            return Outcome(
                "warn",
                f"Sending {expected // 1024**2} MiB took longer than {MULTIPART_TIMEOUT_S:.0f} "
                "seconds, so large uploads were not checked.",
                "The connection to the bucket is slow. Uploads work, but take their time.",
            )
        self.pending_upload = None
        if info.size != expected:
            return Outcome(
                "fail",
                f"The assembled multipart object is {info.size} bytes, expected {expected}.",
                "The provider assembles multipart uploads incorrectly. Use another provider.",
            )
        return Outcome("ok", "A multipart upload was created, completed and verified.")

    async def delete(self) -> Outcome:
        await self.store.delete([self.key])
        if await self.store.head(self.key) is not None:
            return Outcome(
                "fail",
                "The probe object is still there after a delete.",
                "Grant delete permission (s3:DeleteObject, or storage.objects.delete on GCS). "
                "Delete is required for removing photos and face data.",
            )
        return Outcome("ok", "Objects can be deleted.")

    async def cleanup(self) -> None:
        """Remove every probe object, best effort. Runs on success and on every failure."""
        if self.pending_upload is not None:
            with contextlib.suppress(Exception):
                await self.store.abort_multipart(self.mp_key, self.pending_upload)
        with contextlib.suppress(Exception):
            await self.store.delete([self.key, self.cond_key, self.mp_key])
        with contextlib.suppress(Exception):
            async for info in self.store.list(PROBE_PREFIX, page_size=100):
                if info.key in (self.key, self.cond_key, self.mp_key):
                    log.warning("probe object %s could not be removed", info.key)
                    break


def _unknown(step_id: str, why: str) -> CheckResult:
    return CheckResult.of(step_id, TITLES[step_id], Outcome("unknown", why))


async def run_checks(
    store: ObjectStore,
    inspector: BucketInspector | None = None,
    *,
    provider: str,
    bucket: str,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> CheckReport:
    """Run every probe and bucket check; always cleans up. Never raises for provider problems."""
    run = _Runner(store, inspector)
    try:
        connected = await run.step("connectivity", run.connectivity)
        gate = None if connected else "Skipped: the bucket could not be reached."
        wrote = await run.step("write", run.write, skip_reason=gate)
        gate_obj = gate or (None if wrote else "Skipped: the probe object was not stored.")
        await run.step("read", run.read, skip_reason=gate_obj)
        await run.step("range_read", run.range_read, skip_reason=gate_obj)
        await run.step("list", run.list_, skip_reason=gate_obj)
        await run.step("conditional_write", run.conditional_write, skip_reason=gate)
        await run.step("multipart", run.multipart, skip_reason=gate)
        await run.step("delete", run.delete, skip_reason=gate_obj)
        extra = await _inspect(run, connected=connected)
    finally:
        await run.cleanup()
    order = list(TITLES)
    results = {**run.results, **{r.id: r for r in extra}}
    ordered = sorted(results.values(), key=lambda r: order.index(r.id) if r.id in order else 99)
    return CheckReport(provider=provider, bucket=bucket, checked_at=clock(), results=ordered)


async def _inspect(run: _Runner, *, connected: bool) -> list[CheckResult]:
    inspector = run.inspector
    if inspector is None:
        why = "This storage type has no bucket settings to inspect."
        return [_unknown(i, why) for i in ("public_access", "versioning", "lifecycle")]
    if not connected:
        skipped = Outcome("skipped", "Skipped: the bucket could not be reached.")
        return [
            CheckResult.of(i, TITLES[i], skipped)
            for i in ("public_access", "versioning", "lifecycle", "abort_multipart", "clock_skew")
        ]
    # The anonymous read needs the probe object. The delete step has already removed it, so it is
    # re-created briefly rather than kept alive through every other step.
    results = await inspector.bucket_checks()
    anon = await _anonymous_probe(run, inspector)
    merged: list[CheckResult] = []
    for r in results:
        merged.append(_merge_public(r, anon) if r.id == "public_access" else r)
    if not any(r.id == "public_access" for r in results):
        merged.append(_merge_public(_unknown("public_access", "Not inspected."), anon))
    return merged


async def _anonymous_probe(run: _Runner, inspector: BucketInspector) -> bool | None:
    """Create the probe object again, try an unauthenticated read, and remove it."""
    try:
        await run.store.put(run.key, run.body, content_type="application/octet-stream")
    except Exception:
        return None
    try:
        return await inspector.anonymous_read(run.key)
    except Exception:
        return None
    finally:
        with contextlib.suppress(Exception):
            await run.store.delete([run.key])


def _merge_public(admin: CheckResult, anon: bool | None) -> CheckResult:
    """Combine the provider-API view of public access with the anonymous read of the probe."""
    if anon is True:
        return CheckResult(
            id="public_access",
            title=TITLES["public_access"],
            status="fail",
            message="An unauthenticated request could read an object in this bucket. The bucket "
            "is publicly readable.",
            remediation="Turn on the provider's public access block, remove policy statements "
            "or ACL grants for everyone, and run the check again. Objects are encrypted, but a "
            "public bucket still exposes names, sizes and timing.",
            details={**admin.details, "anonymous_read": True},
            duration_ms=admin.duration_ms,
        )
    details = {**admin.details, "anonymous_read": anon}
    if admin.status == "unknown" and anon is False:
        return CheckResult(
            id="public_access",
            title=TITLES["public_access"],
            status="ok",
            message="An unauthenticated read of the probe object was refused. The bucket's "
            "public-access settings could not be inspected with these credentials: "
            f"{admin.message}",
            remediation=admin.remediation,
            details=details,
            duration_ms=admin.duration_ms,
        )
    return CheckResult(
        id=admin.id,
        title=admin.title,
        status=admin.status,
        message=admin.message,
        remediation=admin.remediation,
        details=details,
        duration_ms=admin.duration_ms,
    )
