"""Typed settings. Every value can be set with an ``OPENPHOTOS_`` environment variable."""

from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AfterValidator, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


def _public_url(value: str | None) -> str | None:
    if not value:
        return None
    if not value.startswith(("https://", "http://")):
        raise ValueError("must start with https:// or http://")
    return value.rstrip("/")


CHUNK_BYTES = 64 * 1024  # OPHE v1 chunk size; upload parts are whole chunks


def _part_size(value: int) -> int:
    if value % CHUNK_BYTES:
        raise ValueError("must be a multiple of 65536 (64 KiB)")
    return value


def _setup_token(value: SecretStr | None) -> SecretStr | None:
    if value is not None and len(value.get_secret_value()) < 16:
        raise ValueError("must be at least 16 characters")
    return value


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="OPENPHOTOS_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://openphotos:openphotos@localhost:5432/openphotos"
    host: str = "127.0.0.1"
    port: int = 8080
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_format: Literal["json", "console"] = "json"
    # Accounts and sessions (OP-011); see server/README.md "Accounts and sign-in".
    # Public origin of the instance, e.g. https://photos.example.com. Used to build invite links.
    public_url: Annotated[str | None, AfterValidator(_public_url)] = None
    # Secure cookies with the __Host- prefix. Turn off only for plain-http development.
    cookie_secure: bool = True
    session_idle_days: int = Field(default=30, ge=1)  # sliding expiry
    session_max_days: int = Field(default=90, ge=1)  # absolute lifetime of a session
    elevated_session_hours: int = Field(default=12, ge=1)  # max session age for admin routes
    invite_ttl_days: int = Field(default=7, ge=1)
    reset_link_ttl_hours: int = Field(default=24, ge=1)
    # First-run setup token. Generated and logged at startup unless set here.
    setup_token: Annotated[SecretStr | None, AfterValidator(_setup_token)] = None
    setup_token_required: bool = True
    # Proxies whose X-Forwarded-For is trusted for the client address (passed to uvicorn).
    forwarded_allow_ips: str = "127.0.0.1"
    environment: Literal["development", "test", "production"] = "development"
    # Object storage. "file" is refused when environment="production"; "s3" and "gcs" need a bucket.
    storage_provider: Literal["file", "s3", "gcs"] = "file"
    storage_file_root: Path = Path("./data/objects")
    # S3-compatible storage (storage_provider="s3"). Leave the access key and secret unset to use
    # the AWS default credential chain (environment, shared config, instance or task role).
    storage_s3_bucket: str | None = None
    storage_s3_prefix: str = ""
    storage_s3_endpoint_url: str | None = None  # None means AWS; set for MinIO, R2, B2, Wasabi
    storage_s3_region: str | None = None
    storage_s3_access_key_id: SecretStr | None = None
    storage_s3_secret_access_key: SecretStr | None = None
    storage_s3_path_style: bool = False  # MinIO and most self-hosted servers need True
    # "when_required" for providers that reject botocore's default CRC checksums (verify per
    # provider; see server/README.md).
    storage_s3_checksum_mode: Literal["when_supported", "when_required"] = "when_supported"
    # Google Cloud Storage (storage_provider="gcs"). Credentials, first match wins: the inline
    # service-account JSON, the key file, then Application Default Credentials. An endpoint URL
    # targets an emulator (fake-gcs-server) and turns authentication off.
    storage_gcs_bucket: str | None = None
    storage_gcs_prefix: str = ""
    storage_gcs_endpoint_url: str | None = None
    storage_gcs_credentials_file: Path | None = None
    storage_gcs_credentials_json: SecretStr | None = None
    # Key lifecycle (OP-019); see server/README.md "Keys, recovery kit and backups". The master key
    # itself is never a setting: it is read from OPENPHOTOS_MASTER_KEY_FILE (or the discouraged
    # OPENPHOTOS_MASTER_KEY) by openphotos.crypto.master, outside this object.
    key_cache_ttl_seconds: int = Field(default=600, ge=1)  # unwrapped library and system keys
    kit_reminder_days: int = Field(default=182, ge=1)  # remind owners to check the kit
    # Encrypted database backups (pg_dump -Fc through OPHE into backups/).
    backup_keep_daily: int = Field(default=14, ge=1)
    backup_keep_weekly: int = Field(default=8, ge=0)
    backup_warn_hours: int = Field(default=48, ge=1)
    pg_dump_path: str = "pg_dump"
    pg_restore_path: str = "pg_restore"
    # Job worker (OP-022). LISTEN/NOTIFY wakes the worker at once; polling is the fallback.
    worker_poll_seconds: float = Field(default=5.0, gt=0)
    worker_reclaim_seconds: float = Field(default=30.0, gt=0)  # how often expired leases are swept
    worker_grace_seconds: float = Field(default=30.0, ge=0)  # running jobs get this long on SIGTERM
    worker_max_concurrency: int | None = Field(default=None, ge=1)  # default: CPU cores - 1
    # Resumable uploads (OP-023); see server/README.md "Uploads".
    upload_max_file_bytes: int = Field(default=64 * 1024**3, ge=1, le=1 << 40)
    # Plaintext bytes per part. Raised automatically for files that would need over 10,000 parts.
    # S3 needs at least 5 MiB for every part but the last; keep the default outside tests.
    upload_part_size_bytes: Annotated[int, Field(ge=CHUNK_BYTES), AfterValidator(_part_size)] = (
        8 * 1024 * 1024
    )
    upload_session_ttl_hours: int = Field(default=7 * 24, ge=24)  # resumable for at least a day
    upload_max_sessions_per_user: int = Field(default=32, ge=1)  # open sessions at once
    upload_max_parallel_parts: int = Field(default=8, ge=1)  # part requests in memory, per process
    # Completion hashes by reading the object back when the API process did not see every part in
    # order; up to this size inline, above it in an ``upload-verify`` job.
    upload_inline_verify_max_bytes: int = Field(default=64 * 1024 * 1024, ge=0)
    # Per user and per API process, requests per minute.
    upload_rate_create_per_minute: int = Field(default=240, ge=1)  # create, check, complete, abort
    upload_rate_parts_per_minute: int = Field(default=1200, ge=1)


@lru_cache
def get_settings() -> Settings:
    return Settings()
