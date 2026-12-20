from pathlib import Path
from typing import get_args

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


def test_every_configured_provider_has_an_adapter() -> None:
    # Settings only accepts providers that exist; a value that slipped past it is reported as such.
    assert get_args(Settings.model_fields["storage_provider"].annotation) == ("file", "s3", "gcs")
    settings = Settings.model_construct(storage_provider="azure")
    with pytest.raises(ProviderNotImplementedError, match="not implemented"):
        create_store(settings)
