"""Bucket inspection for Google Cloud Storage (JSON API: bucket metadata and IAM policy).

As with S3, a check the credentials may not run answers ``unknown`` with an explanation.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import quote

from openphotos.storage.checks.clock import skew_outcome
from openphotos.storage.checks.probes import TITLES
from openphotos.storage.checks.report import CheckResult, Outcome
from openphotos.storage.checks.s3 import OUR_AREAS, anonymous_get, overlaps
from openphotos.storage.errors import PermissionDenied, StorageError
from openphotos.storage.gcs import GCS_ROOT, MPU_DIR, GCSStore

PUBLIC_MEMBERS = {"allUsers": "everyone", "allAuthenticatedUsers": "any Google account"}

# Longer than an upload session lives (OPENPHOTOS_UPLOAD_SESSION_TTL_HOURS, 7 days): parts of a
# session that is still resumable must not be deleted under it (OP-023).
SUGGESTED_CLEANUP_RULE = {
    "action": {"type": "Delete"},
    "condition": {"age": 8, "matchesPrefix": [MPU_DIR]},
}


def public_bindings(policy: dict[str, Any]) -> list[str]:
    found: list[str] = []
    for binding in policy.get("bindings", []):
        for member in binding.get("members", []):
            if member in PUBLIC_MEMBERS:
                found.append(f"{PUBLIC_MEMBERS[member]} ({member}) has {binding.get('role')}")
    return found


def analyze_lifecycle(rules: list[dict[str, Any]], key_prefix: str) -> tuple[list[str], bool]:
    """Return ``(risks, has_cleanup_rule)``: rules that could delete or move live objects, and
    whether something removes the temporary multipart area (``!mpu/``)."""
    areas = [key_prefix + a for a in OUR_AREAS]
    mpu = key_prefix + MPU_DIR
    risks: list[str] = []
    cleanup = False
    for index, rule in enumerate(rules, start=1):
        action = (rule.get("action") or {}).get("type")
        cond = rule.get("condition") or {}
        label = f"rule {index}"
        if action == "AbortIncompleteMultipartUpload":
            cleanup = True
            continue
        noncurrent_only = (
            cond.get("isLive") is False
            or "numNewerVersions" in cond
            or "daysSinceNoncurrentTime" in cond
            or "noncurrentTimeBefore" in cond
        )
        if action not in ("Delete", "SetStorageClass") or noncurrent_only:
            continue
        prefixes: list[str] = list(cond.get("matchesPrefix") or [])
        if prefixes and not any(overlaps(p, areas) for p in prefixes):
            if action == "Delete" and any(overlaps(p, [mpu]) for p in prefixes):
                cleanup = True
            continue
        where = f"prefix {', '.join(prefixes)!r}" if prefixes else "the whole bucket"
        if action == "Delete":
            risks.append(f"{label} deletes objects ({where})")
        else:
            target = (rule.get("action") or {}).get("storageClass", "another storage class")
            risks.append(f"{label} moves objects to {target} ({where})")
    return risks, cleanup


class GCSInspector:
    def __init__(
        self,
        store: GCSStore,
        *,
        anonymous_probe: bool = True,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._store = store
        self._cfg = store.config
        self._anonymous = anonymous_probe
        self._clock = clock

    async def _get(self, suffix: str = "") -> tuple[str, dict[str, Any], str | None]:
        """``(kind, json, date)`` with kind ok, denied or error."""
        try:
            data, date = await self._store.bucket_api_get(suffix)
        except PermissionDenied:
            return "denied", {}, None
        except StorageError:
            return "error", {}, None
        return "ok", data, date

    async def bucket_checks(self) -> list[CheckResult]:
        kind, meta, date = await self._get()
        iam_kind, iam, _ = await self._get("/iam")
        lifecycle, cleanup = _lifecycle(kind, meta, self._cfg.prefix)
        outcomes = {
            "public_access": _public_access(kind, meta, iam_kind, iam),
            "versioning": _versioning(kind, meta),
            "lifecycle": lifecycle,
            "abort_multipart": cleanup,
            "clock_skew": self._clock_skew(date),
            "egress": _egress(kind, meta, bool(self._cfg.endpoint_url)),
        }
        return [CheckResult.of(i, TITLES[i], o) for i, o in outcomes.items()]

    def _clock_skew(self, date: str | None) -> Outcome:
        if not date:
            return Outcome("unknown", "The provider did not report its time, so skew is unknown.")
        try:
            server = parsedate_to_datetime(date).astimezone(UTC)
        except (TypeError, ValueError):
            return Outcome("unknown", "The provider's time could not be read.")
        return skew_outcome(self._clock(), server)

    async def anonymous_read(self, key: str) -> bool | None:
        if not self._anonymous or self._cfg.endpoint_url:
            return None  # an emulator's public URLs say nothing about a real bucket
        url = f"{GCS_ROOT}/{self._cfg.bucket}/{quote(self._cfg.prefix + key, safe='/')}"
        return await anonymous_get(url)


def _no_metadata(what: str) -> Outcome:
    return Outcome(
        "unknown",
        f"These credentials are not allowed to read the bucket's {what}, so it was not checked.",
        "Optional: grant storage.buckets.get (for example through "
        "roles/storage.legacyBucketReader), or check it in the Cloud console yourself.",
    )


def _public_access(kind: str, meta: dict[str, Any], iam_kind: str, iam: dict[str, Any]) -> Outcome:
    pap = (meta.get("iamConfiguration") or {}).get("publicAccessPrevention")
    details = {"public_access_prevention": pap, "iam": iam_kind}
    findings = public_bindings(iam) if iam_kind == "ok" else []
    if findings:
        return Outcome(
            "fail",
            "The bucket is publicly accessible: " + "; ".join(findings) + ".",
            "Remove allUsers and allAuthenticatedUsers from the bucket's IAM policy and set "
            "public access prevention to 'enforced', then check again.",
            details,
        )
    if pap == "enforced":
        return Outcome("ok", "Public access prevention is enforced.", None, details)
    if iam_kind == "ok":
        return Outcome(
            "ok",
            "The bucket's IAM policy grants nothing to allUsers or allAuthenticatedUsers.",
            "As defense in depth, set public access prevention to 'enforced'.",
            details,
        )
    return Outcome(
        "unknown",
        "Public access could not be inspected: these credentials cannot read the bucket's IAM "
        "policy (or the provider does not offer it).",
        "Optional: grant storage.buckets.getIamPolicy, or check the bucket's permissions in the "
        "Cloud console yourself.",
        details,
    )


def _versioning(kind: str, meta: dict[str, Any]) -> Outcome:
    if kind != "ok":
        return _no_metadata("versioning")
    if (meta.get("versioning") or {}).get("enabled"):
        return Outcome(
            "warn",
            "Object versioning is on. Deleted and replaced objects are kept as noncurrent "
            "versions and billed, and deleting a person's face data does not remove them.",
            "Turn versioning off, or add a lifecycle rule that deletes noncurrent versions "
            "after a few days, and understand that until then deleted data persists.",
            {"enabled": True},
        )
    return Outcome("ok", "Object versioning is off.", None, {"enabled": False})


def _lifecycle(kind: str, meta: dict[str, Any], key_prefix: str) -> tuple[Outcome, Outcome]:
    if kind != "ok":
        return _no_metadata("lifecycle rules"), _no_metadata("lifecycle rules")
    rules = list((meta.get("lifecycle") or {}).get("rule") or [])
    risks, cleanup = analyze_lifecycle(rules, key_prefix)
    lifecycle = (
        Outcome(
            "warn",
            "Lifecycle rules could delete or move your photos: " + "; ".join(risks) + ".",
            "Remove these rules or limit them with matchesPrefix to a prefix OpenPhotos does "
            "not use. OpenPhotos keeps originals under o/, derivatives under d/.",
            {"rules": len(rules), "risks": risks},
        )
        if risks
        else Outcome(
            "ok", "No lifecycle rule deletes or moves OpenPhotos objects.", None,
            {"rules": len(rules)},
        )
    )  # fmt: skip
    abort = (
        Outcome("ok", "Temporary multipart objects are cleaned up by a lifecycle rule.")
        if cleanup
        else Outcome(
            "warn",
            "Nothing removes abandoned multipart uploads. GCS uploads are assembled from "
            f"temporary objects under {MPU_DIR}; an interrupted upload leaves them behind, "
            "billed.",
            f"Add a lifecycle rule that deletes objects older than 8 days with matchesPrefix "
            f"'{key_prefix + MPU_DIR}'.",
            {"suggested_rule": {**SUGGESTED_CLEANUP_RULE, "condition": {
                "age": 8, "matchesPrefix": [key_prefix + MPU_DIR]}}},
        )
    )  # fmt: skip
    return lifecycle, abort


def _egress(kind: str, meta: dict[str, Any], emulator: bool) -> Outcome:
    location = meta.get("location") if kind == "ok" else None
    details = {"location": location, "location_type": meta.get("locationType")}
    where = f" in {location}" if location else ""
    if emulator:
        return Outcome(
            "info", "This is a GCS emulator, so there are no egress costs.", None, details
        )
    return Outcome(
        "info",
        f"This is a Google Cloud Storage bucket{where}. Reads that leave Google Cloud, or leave "
        "the bucket's location, are billed per GB. Run the server in the same region to avoid "
        "egress fees.",
        "Check current Google Cloud network egress pricing before importing a large library.",
        details,
    )
