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
    # Object storage. Only "file" exists so far, and it is refused when environment="production".
    storage_provider: Literal["file", "s3", "gcs"] = "file"
    storage_file_root: Path = Path("./data/objects")


@lru_cache
def get_settings() -> Settings:
    return Settings()
