"""Build an ``ObjectStore`` from settings."""

from openphotos.config import Settings
from openphotos.storage.errors import StorageError
from openphotos.storage.file import FileStore
from openphotos.storage.gcs import GCSConfig, GCSStore
from openphotos.storage.protocol import ObjectStore
from openphotos.storage.s3 import S3Config, S3Store


class ProviderNotImplementedError(StorageError, NotImplementedError):
    """The configured storage provider has no adapter yet."""


class StorageConfigError(StorageError):
    """The storage settings are unusable (for example FileStore in production)."""


class StorageNotConfigured(StorageConfigError):  # noqa: N818 - reads as a state
    """No bucket is connected yet: the owner has not saved one in the setup wizard and the
    environment names none that can be used. Not a failure of whatever needed the bucket; it
    works once the wizard is done (``StoreProvider`` loads the saved connection then)."""


def create_store(settings: Settings) -> ObjectStore:
    provider = settings.storage_provider
    if provider == "file":
        if settings.environment == "production":
            raise StorageConfigError(
                "storage_provider=file is for tests and development only; "
                "configure s3 or gcs for production"
            )
        return FileStore(settings.storage_file_root)
    if provider == "s3":
        if not settings.storage_s3_bucket:
            raise StorageConfigError("storage_provider=s3 needs OPENPHOTOS_STORAGE_S3_BUCKET")
        try:
            return S3Store(
                S3Config(
                    bucket=settings.storage_s3_bucket,
                    prefix=settings.storage_s3_prefix,
                    endpoint_url=settings.storage_s3_endpoint_url,
                    region=settings.storage_s3_region,
                    access_key_id=settings.storage_s3_access_key_id,
                    secret_access_key=settings.storage_s3_secret_access_key,
                    path_style=settings.storage_s3_path_style,
                    checksum_mode=settings.storage_s3_checksum_mode,
                )
            )
        except ValueError as exc:  # messages never contain secrets
            raise StorageConfigError(f"invalid S3 settings: {exc}") from exc
    if provider == "gcs":
        if not settings.storage_gcs_bucket:
            raise StorageConfigError("storage_provider=gcs needs OPENPHOTOS_STORAGE_GCS_BUCKET")
        if settings.storage_gcs_credentials_json and settings.storage_gcs_credentials_file:
            raise StorageConfigError(
                "set OPENPHOTOS_STORAGE_GCS_CREDENTIALS_JSON or _CREDENTIALS_FILE, not both"
            )
        try:
            return GCSStore(
                GCSConfig(
                    bucket=settings.storage_gcs_bucket,
                    prefix=settings.storage_gcs_prefix,
                    endpoint_url=settings.storage_gcs_endpoint_url,
                    credentials_json=settings.storage_gcs_credentials_json,
                    credentials_file=settings.storage_gcs_credentials_file,
                )
            )
        except ValueError as exc:  # messages never contain secrets
            raise StorageConfigError(f"invalid GCS settings: {exc}") from exc
    raise ProviderNotImplementedError(f"storage provider {provider!r} is not implemented yet")
