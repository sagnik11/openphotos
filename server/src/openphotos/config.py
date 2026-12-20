"""Typed settings. Every value can be set with an ``OPENPHOTOS_`` environment variable."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="OPENPHOTOS_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://openphotos:openphotos@localhost:5432/openphotos"
    host: str = "127.0.0.1"
    port: int = 8080
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_format: Literal["json", "console"] = "json"
    environment: Literal["development", "test", "production"] = "development"
    # Object storage. Only "file" exists so far, and it is refused when environment="production".
    storage_provider: Literal["file", "s3", "gcs"] = "file"
    storage_file_root: Path = Path("./data/objects")


@lru_cache
def get_settings() -> Settings:
    return Settings()
