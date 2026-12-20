"""Build an ``ObjectStore`` from settings."""

from openphotos.config import Settings
from openphotos.storage.errors import StorageError
from openphotos.storage.file import FileStore
from openphotos.storage.protocol import ObjectStore


class ProviderNotImplementedError(StorageError, NotImplementedError):
    """The configured storage provider has no adapter yet."""


class StorageConfigError(StorageError):
    """The storage settings are unusable (for example FileStore in production)."""


def create_store(settings: Settings) -> ObjectStore:
    provider = settings.storage_provider
    if provider == "file":
        if settings.environment == "production":
            raise StorageConfigError(
                "storage_provider=file is for tests and development only; "
                "configure s3 or gcs for production"
            )
        return FileStore(settings.storage_file_root)
    raise ProviderNotImplementedError(
        f"storage provider {provider!r} is not implemented yet (S3: OP-014, GCS: OP-015)"
    )
