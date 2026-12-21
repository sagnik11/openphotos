"""Bucket inspection for S3 and S3-compatible providers.

Each check uses the provider API that answers the question and degrades to ``unknown`` (never a
failure) when the key may not call it, the provider has not implemented it, or it cannot be
reached. A least-privilege key does not need these permissions; they are optional and listed in
server/README.md.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import quote

import aiohttp
from botocore.exceptions import ClientError

from openphotos.storage.checks.clock import skew_outcome
from openphotos.storage.checks.probes import TITLES
from openphotos.storage.checks.report import CheckResult, Outcome
from openphotos.storage.s3 import S3Store, is_r2_endpoint

log = logging.getLogger("openphotos.storage.checks")

#: Where OpenPhotos keeps objects, relative to the configured key prefix.
OUR_AREAS = ("o/", "d/", "keys/", "backups/", "meta/")

SUGGESTED_ABORT_RULE = {
    "ID": "openphotos-abort-incomplete-multipart",
    "Status": "Enabled",
    "Filter": {"Prefix": ""},
    "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 7},
}

_DENIED = {"AccessDenied", "AllAccessDisabled", "Forbidden", "403", "AccountProblem"}
_UNSUPPORTED = {
    "NotImplemented",
    "XNotImplemented",
    "MethodNotAllowed",
    "UnsupportedOperation",
    "InvalidRequest",
    "501",
    "405",
}
_MISSING = {
    "NoSuchPublicAccessBlockConfiguration",
    "NoSuchBucketPolicy",
    "NoSuchLifecycleConfiguration",
    "ServerSideEncryptionConfigurationNotFoundError",
}


@dataclass(frozen=True, slots=True)
class Reply:
    """One bucket-API answer: ``kind`` is ok, missing, denied, unsupported or error."""

    kind: str
    value: dict[str, Any]
    date: str | None = None


def _date(response: dict[str, Any]) -> str | None:
    headers = response.get("ResponseMetadata", {}).get("HTTPHeaders", {})
    return headers.get("date")


def classify(exc: BaseException) -> Reply:
    if isinstance(exc, ClientError):
        error = exc.response.get("Error", {})
        code = str(error.get("Code", ""))
        status = str(exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode", ""))
        date = _date(exc.response)
        if code in _MISSING:
            return Reply("missing", {}, date)
        if code in _DENIED or status == "403":
            return Reply("denied", {}, date)
        if code in _UNSUPPORTED or status in ("501", "405"):
            return Reply("unsupported", {}, date)
        return Reply("error", {"code": code or status}, date)
    return Reply("error", {"code": type(exc).__name__})


def rule_prefix(rule: dict[str, Any]) -> str | None:
    """The key prefix a lifecycle rule applies to, ``""`` for the whole bucket, or ``None`` when
    it only applies to tagged objects (OpenPhotos never tags objects)."""
    flt = rule.get("Filter")
    if flt is None:
        return str(rule.get("Prefix") or "")
    if "Tag" in flt:
        return None
    and_ = flt.get("And")
    if and_ is not None:
        return None if and_.get("Tags") else str(and_.get("Prefix") or "")
    return str(flt.get("Prefix") or "")


def overlaps(rule_prefix_: str, areas: list[str]) -> bool:
    return any(a.startswith(rule_prefix_) or rule_prefix_.startswith(a) for a in areas)


def analyze_lifecycle(rules: list[dict[str, Any]], key_prefix: str) -> tuple[list[str], bool]:
    """Return ``(risks, has_abort_rule)`` for the enabled rules that reach our objects."""
    areas = [key_prefix + a for a in OUR_AREAS]
    risks: list[str] = []
    has_abort = False
    for rule in rules:
        if rule.get("Status") != "Enabled":
            continue
        prefix = rule_prefix(rule)
        if prefix is None or not overlaps(prefix, areas):
            continue
        name = str(rule.get("ID") or "(unnamed rule)")
        where = f"prefix {prefix!r}" if prefix else "the whole bucket"
        expiration = rule.get("Expiration") or {}
        if "Days" in expiration or "Date" in expiration:
            risks.append(f"rule {name} deletes objects ({where})")
        transitions = rule.get("Transitions") or []
        if transitions:
            classes = ", ".join(sorted({str(t.get("StorageClass")) for t in transitions}))
            risks.append(f"rule {name} moves objects to {classes} ({where})")
        if "AbortIncompleteMultipartUpload" in rule:
            has_abort = True
    return risks, has_abort


def public_acl_grants(acl: dict[str, Any]) -> list[str]:
    found: list[str] = []
    for grant in acl.get("Grants", []):
        uri = str(grant.get("Grantee", {}).get("URI", ""))
        who = (
            "everyone"
            if uri.endswith("/global/AllUsers")
            else "any AWS account"
            if uri.endswith("/global/AuthenticatedUsers")
            else None
        )
        if who and grant.get("Permission") in ("READ", "WRITE", "FULL_CONTROL"):
            found.append(f"an ACL grants {grant['Permission']} to {who}")
    return found


class S3Inspector:
    def __init__(
        self,
        store: S3Store,
        *,
        anonymous_probe: bool = True,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._store = store
        self._cfg = store.config
        self._anonymous = anonymous_probe
        self._clock = clock
        self._head: Reply | None = None

    async def _call(self, method: str, **kwargs: Any) -> Reply:
        try:
            client = await self._store.raw_client()
            response: dict[str, Any] = await getattr(client, method)(
                Bucket=self._cfg.bucket, **kwargs
            )
        except Exception as exc:
            return classify(exc)
        return Reply("ok", response, _date(response))

    async def _head_bucket(self) -> Reply:
        if self._head is None:
            self._head = await self._call("head_bucket")
        return self._head

    # -- the checks --------------------------------------------------------------------------

    async def bucket_checks(self) -> list[CheckResult]:
        lifecycle, abort = await self._lifecycle()
        outcomes = {
            "public_access": await self._public_access(),
            "versioning": await self._versioning(),
            "lifecycle": lifecycle,
            "abort_multipart": abort,
            "clock_skew": await self._clock_skew(),
            "egress": await self._egress(),
        }
        return [CheckResult.of(i, TITLES[i], o) for i, o in outcomes.items()]

    async def _public_access(self) -> Outcome:
        pab = await self._call("get_public_access_block")
        policy = await self._call("get_bucket_policy_status")
        acl = await self._call("get_bucket_acl")
        config = pab.value.get("PublicAccessBlockConfiguration", {}) if pab.kind == "ok" else {}
        fully_blocked = bool(config) and all(
            config.get(k)
            for k in (
                "BlockPublicAcls",
                "IgnorePublicAcls",
                "BlockPublicPolicy",
                "RestrictPublicBuckets",
            )
        )
        findings: list[str] = []
        if policy.kind == "ok" and policy.value.get("PolicyStatus", {}).get("IsPublic"):
            findings.append("the bucket policy makes it public")
        if acl.kind == "ok" and not config.get("IgnorePublicAcls"):
            findings += public_acl_grants(acl.value)
        details = {
            "public_access_block": pab.kind,
            "policy_status": policy.kind,
            "acl": acl.kind,
            "all_blocks_on": fully_blocked,
        }
        if findings:
            return Outcome(
                "fail",
                "The bucket is publicly accessible: " + "; ".join(findings) + ".",
                "Turn on all four Block Public Access settings for the bucket, remove policy "
                "statements with Principal '*' and ACL grants to everyone, then check again.",
                details,
            )
        if fully_blocked:
            return Outcome("ok", "Block Public Access is fully on for this bucket.", None, details)
        known = all(r.kind in ("ok", "missing") for r in (pab, policy, acl))
        if known:
            return Outcome(
                "ok",
                "The bucket policy and ACLs do not make this bucket public.",
                "As defense in depth, turn on all four Block Public Access settings.",
                details,
            )
        unreadable = [
            name
            for name, r in (
                ("Block Public Access", pab),
                ("policy status", policy),
                ("ACL", acl),
            )
            if r.kind not in ("ok", "missing")
        ]
        return Outcome(
            "unknown",
            "Public access could not be fully inspected: these credentials cannot read "
            f"{', '.join(unreadable)} (or the provider does not offer it).",
            "Optional: allow s3:GetBucketPublicAccessBlock, s3:GetBucketPolicyStatus and "
            "s3:GetBucketAcl for this key, or check the bucket's public access in the provider "
            "console yourself.",
            details,
        )

    async def _versioning(self) -> Outcome:
        reply = await self._call("get_bucket_versioning")
        if reply.kind != "ok":
            return _unknown_api(reply, "versioning", "s3:GetBucketVersioning")
        status = reply.value.get("Status")
        if status == "Enabled":
            return Outcome(
                "warn",
                "Versioning is on. Deleted and replaced objects are kept as old versions and "
                "billed, and deleting a person's face data does not remove those versions.",
                "Suspend versioning, or add a lifecycle rule that expires noncurrent versions "
                "after a few days, and understand that until then deleted data persists.",
                {"status": "Enabled"},
            )
        if status == "Suspended":
            return Outcome(
                "info",
                "Versioning is suspended. Versions created earlier may still exist.",
                "Check for and expire old noncurrent versions if you want them gone.",
                {"status": "Suspended"},
            )
        return Outcome("ok", "Versioning is off.", None, {"status": "off"})

    async def _lifecycle(self) -> tuple[Outcome, Outcome]:
        reply = await self._call("get_bucket_lifecycle_configuration")
        if reply.kind == "missing":
            rules: list[dict[str, Any]] = []
        elif reply.kind == "ok":
            rules = list(reply.value.get("Rules", []))
        else:
            return (
                _unknown_api(reply, "lifecycle rules", "s3:GetLifecycleConfiguration"),
                _unknown_api(reply, "lifecycle rules", "s3:GetLifecycleConfiguration"),
            )
        risks, has_abort = analyze_lifecycle(rules, self._cfg.prefix)
        lifecycle = (
            Outcome(
                "warn",
                "Lifecycle rules could delete or move your photos: " + "; ".join(risks) + ".",
                "Remove these rules or limit them to a prefix OpenPhotos does not use. "
                "OpenPhotos keeps originals under o/, derivatives under d/.",
                {"rules": len(rules), "risks": risks},
            )
            if risks
            else Outcome(
                "ok", "No lifecycle rule deletes or moves OpenPhotos objects.", None,
                {"rules": len(rules)},
            )
        )  # fmt: skip
        abort = (
            Outcome("ok", "An abort-incomplete-multipart-upload rule exists.")
            if has_abort
            else Outcome(
                "warn",
                "No rule aborts incomplete multipart uploads. Interrupted uploads leave hidden "
                "parts that are billed until aborted.",
                "Add a lifecycle rule that aborts incomplete multipart uploads after 7 days.",
                {"suggested_rule": SUGGESTED_ABORT_RULE},
            )
        )
        return lifecycle, abort

    async def _clock_skew(self) -> Outcome:
        reply = await self._head_bucket()
        if not reply.date:
            return Outcome("unknown", "The provider did not report its time, so skew is unknown.")
        try:
            server = parsedate_to_datetime(reply.date).astimezone(UTC)
        except (TypeError, ValueError):
            return Outcome("unknown", "The provider's time could not be read.")
        return skew_outcome(self._clock(), server)

    async def _egress(self) -> Outcome:
        head = await self._head_bucket()
        region = (
            head.value.get("ResponseMetadata", {}).get("HTTPHeaders", {}).get("x-amz-bucket-region")
            or self._cfg.region
        )
        details = {"region": region, "endpoint": bool(self._cfg.endpoint_url)}
        if is_r2_endpoint(self._cfg.endpoint_url):
            return Outcome(
                "info",
                "This is a Cloudflare R2 bucket. R2 has no egress fees, so reading photos back "
                "does not add transfer costs. Storage and requests are still billed.",
                "Check Cloudflare's R2 pricing for storage and requests before importing a large "
                "library.",
                details | {"provider": "r2"},
            )
        if self._cfg.endpoint_url:
            return Outcome(
                "info",
                "Reading photos from this provider may cost egress fees, depending on the "
                "provider and where this server runs. Thumbnails are cached locally to keep "
                "reads down.",
                "Check your provider's egress and request pricing before importing a large "
                "library.",
                details,
            )
        where = f" in {region}" if region else ""
        return Outcome(
            "info",
            f"This is an AWS bucket{where}. Reads that leave AWS, or cross regions, are billed "
            "per GB. Run the server in the same region to avoid egress fees.",
            "Check current AWS data transfer pricing before importing a large library.",
            details,
        )

    # -- anonymous read ----------------------------------------------------------------------

    def _object_url(self, key: str) -> str:
        cfg = self._cfg
        full = quote(cfg.prefix + key, safe="/")
        if cfg.endpoint_url:
            return f"{cfg.endpoint_url.rstrip('/')}/{cfg.bucket}/{full}"
        return f"https://s3.{cfg.region or 'us-east-1'}.amazonaws.com/{cfg.bucket}/{full}"

    async def anonymous_read(self, key: str) -> bool | None:
        if not self._anonymous:
            return None
        return await anonymous_get(self._object_url(key))


async def anonymous_get(url: str) -> bool | None:
    """True if an unauthenticated GET returns the object, False if refused or missing."""
    timeout = aiohttp.ClientTimeout(total=10)
    try:
        async with (
            aiohttp.ClientSession(timeout=timeout) as session,
            session.get(url, allow_redirects=False) as response,
        ):
            if response.status in (200, 206):
                return True
            if response.status in (301, 302, 307, 400):
                return None  # wrong region or addressing style: inconclusive
            return False if response.status in (401, 403, 404) else None
    except (aiohttp.ClientError, TimeoutError, OSError):
        return None


def _unknown_api(reply: Reply, what: str, permission: str) -> Outcome:
    if reply.kind == "denied":
        return Outcome(
            "unknown",
            f"These credentials are not allowed to read the bucket's {what}, so it was not "
            "checked.",
            f"Optional: allow {permission} for this key, or check {what} in the provider "
            "console yourself.",
        )
    if reply.kind == "unsupported":
        return Outcome(
            "unknown", f"This provider does not offer an API to read the bucket's {what}."
        )
    return Outcome(
        "unknown",
        f"The bucket's {what} could not be read ({reply.value.get('code', 'request failed')}).",
    )
