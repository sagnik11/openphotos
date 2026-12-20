from pathlib import Path

import pytest

from openphotos.config import Settings
from openphotos.storage import (
    FileStore,
    ProviderNotImplementedError,
    StorageConfigError,
    create_store,
)


def test_file_provider_builds_a_filestore(tmp_path: Path) -> None:
    store = create_store(Settings(storage_provider="file", storage_file_root=tmp_path / "s"))
    assert isinstance(store, FileStore)
    assert (tmp_path / "s" / "objects").is_dir()


def test_file_provider_is_refused_in_production(tmp_path: Path) -> None:
    settings = Settings(environment="production", storage_file_root=tmp_path / "s")
    with pytest.raises(StorageConfigError, match="development only"):
        create_store(settings)
    assert not (tmp_path / "s").exists()


@pytest.mark.parametrize("provider", ["s3", "gcs"])
def test_other_providers_are_not_implemented_yet(provider: str) -> None:
    with pytest.raises(ProviderNotImplementedError, match="not implemented yet"):
        create_store(Settings(storage_provider=provider))  # type: ignore[arg-type]
