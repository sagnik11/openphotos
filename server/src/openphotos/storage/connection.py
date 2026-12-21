"""Bucket connection settings and credentials as the wizard handles them (OP-016).

``StorageSettings`` is everything about a bucket connection that is not secret. ``Credentials``
holds the secret part; its fields are ``SecretStr`` so a stray ``repr`` or log line shows
asterisks. ``connect`` builds a store plus the matching bucket inspector from the two.
"""

import json
from dataclasses import dataclass
from typing import Literal

from pydantic import SecretStr

from openphotos.storage.checks.gcs import GCSInspector
from openphotos.storage.checks.probes import BucketInspector
from openphotos.storage.checks.s3 import S3Inspector
from openphotos.storage.factory import StorageConfigError
from openphotos.storage.gcs import GCSConfig, GCSStore
from openphotos.storage.protocol import ObjectStore
from openphotos.storage.retry import DEFAULT_POLICY, RetryPolicy
from openphotos.storage.s3 import S3Config, S3Store

Provider = Literal["s3", "gcs"]
ChecksumMode = Literal["when_supported", "when_required"]
CredentialsKind = Literal["access_key", "service_account"]

#: Checks fail fast: two attempts per call instead of the runtime default of five.
CHECK_POLICY = RetryPolicy(attempts=2, base_delay_s=0.2, max_delay_s=1.0)


@dataclass(frozen=True, slots=True)
class StorageSettings:
    provider: Provider
    bucket: str
    prefix: str = ""
    region: str | None = None
    endpoint: str | None = None
    path_style: bool = False
    # None: chosen per endpoint (``openphotos.storage.s3.resolve_checksum_mode``).
    checksum_mode: ChecksumMode | None = None

    def same_bucket(self, other: "StorageSettings") -> bool:
        """Whether both point at the same place objects live (provider, bucket, endpoint, prefix).

        Region, path style and checksum mode are how we talk to a bucket, not which bucket it is.
        """
        return (self.provider, self.bucket, self.endpoint or None, self.prefix.strip("/")) == (
            other.provider,
            other.bucket,
            other.endpoint or None,
            other.prefix.strip("/"),
        )


@dataclass(frozen=True, slots=True)
class Credentials:
    """The secret part of a bucket connection. Never log, return or audit its contents."""

    access_key_id: SecretStr | None = None
    secret_access_key: SecretStr | None = None
    service_account_json: SecretStr | None = None

    @property
    def kind(self) -> CredentialsKind:
        return "service_account" if self.service_account_json is not None else "access_key"

    def hint(self) -> str | None:
        """Non-secret identifier to show the owner: the last four characters of the key id."""
        if self.access_key_id is not None:
            return self.access_key_id.get_secret_value()[-4:]
        if self.service_account_json is not None:
            try:
                key_id = json.loads(self.service_account_json.get_secret_value()).get(
                    "private_key_id"
                )
            except ValueError:
                return None
            return key_id[-4:] if isinstance(key_id, str) and key_id else None
        return None

    def to_bytes(self) -> bytes:
        """Serialized form that gets sealed under ``K_secrets``."""
        data: dict[str, str | int] = {"v": 1, "kind": self.kind}
        if self.access_key_id is not None and self.secret_access_key is not None:
            data["access_key_id"] = self.access_key_id.get_secret_value()
            data["secret_access_key"] = self.secret_access_key.get_secret_value()
        if self.service_account_json is not None:
            data["service_account_json"] = self.service_account_json.get_secret_value()
        return json.dumps(data, separators=(",", ":")).encode()

    @classmethod
    def from_bytes(cls, raw: bytes) -> "Credentials":
        data = json.loads(raw)
        if data.get("v") != 1:
            raise ValueError("unknown credentials format")
        if data.get("kind") == "service_account":
            return cls(service_account_json=SecretStr(data["service_account_json"]))
        return cls(
            access_key_id=SecretStr(data["access_key_id"]),
            secret_access_key=SecretStr(data["secret_access_key"]),
        )

    def __repr__(self) -> str:
        return f"Credentials(kind={self.kind!r}, <redacted>)"


def build_store(
    settings: StorageSettings,
    credentials: Credentials | None,
    *,
    retry_policy: RetryPolicy = DEFAULT_POLICY,
) -> ObjectStore:
    """Create the store for ``settings``. ``credentials=None`` uses the provider's ambient
    credentials (the AWS default chain, or Application Default Credentials on GCP).

    Raises ``StorageConfigError`` for unusable settings; its message never contains secrets.
    """
    try:
        if settings.provider == "s3":
            if credentials is not None and credentials.kind != "access_key":
                raise ValueError("S3 needs an access key id and secret, not a service account")
            return S3Store(
                S3Config(
                    bucket=settings.bucket,
                    prefix=settings.prefix,
                    endpoint_url=settings.endpoint,
                    region=settings.region,
                    access_key_id=credentials.access_key_id if credentials else None,
                    secret_access_key=credentials.secret_access_key if credentials else None,
                    path_style=settings.path_style,
                    checksum_mode=settings.checksum_mode,
                ),
                retry_policy=retry_policy,
            )
        if credentials is not None and credentials.kind != "service_account":
            raise ValueError("GCS needs a service account key, not an access key")
        return GCSStore(
            GCSConfig(
                bucket=settings.bucket,
                prefix=settings.prefix,
                endpoint_url=settings.endpoint,
                credentials_json=credentials.service_account_json if credentials else None,
            ),
            retry_policy=retry_policy,
        )
    except ValueError as exc:  # config validation messages never contain secrets
        raise StorageConfigError(f"invalid {settings.provider.upper()} settings: {exc}") from exc


@dataclass
class Connection:
    """A store and the inspector for its bucket-level settings."""

    store: ObjectStore
    inspector: BucketInspector | None

    async def aclose(self) -> None:
        closer = getattr(self.store, "aclose", None)
        if closer is not None:
            await closer()


def connect(
    settings: StorageSettings,
    credentials: Credentials | None,
    *,
    retry_policy: RetryPolicy = CHECK_POLICY,
    anonymous_probe: bool = True,
) -> Connection:
    store = build_store(settings, credentials, retry_policy=retry_policy)
    inspector: BucketInspector | None = None
    if isinstance(store, S3Store):
        inspector = S3Inspector(store, anonymous_probe=anonymous_probe)
    elif isinstance(store, GCSStore):
        inspector = GCSInspector(store, anonymous_probe=anonymous_probe)
    return Connection(store, inspector)
