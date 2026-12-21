import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from openphotos import __version__
from openphotos.api import admin_jobs, admin_storage, auth, health, keys, uploads, users
from openphotos.api.keygate import KeyGateMiddleware, run_key_checks
from openphotos.auth.accounts import users_exist
from openphotos.auth.csrf import CSRF_HEADER, CSRFMiddleware
from openphotos.auth.tokens import new_token
from openphotos.config import Settings, get_settings
from openphotos.db.session import create_engine, create_sessionmaker
from openphotos.keys.keyring import Keyring
from openphotos.logging import configure_logging
from openphotos.storage.runtime import StoreProvider
from openphotos.uploads.runtime import UploadRuntime

log = logging.getLogger("openphotos.api")

DESCRIPTION = f"""
OpenPhotos server API.

Authentication is a session cookie (`__Host-openphotos_session`, or `openphotos_session` when
`OPENPHOTOS_COOKIE_SECURE=false`) set by `/api/auth/setup`, `/api/auth/login`,
`/api/auth/invites/accept` and `/api/auth/reset`.

Every `POST`, `PUT`, `PATCH` and `DELETE` request must send the header
`{CSRF_HEADER}: 1`, or it is refused with 403 `csrf_failed`.
"""


async def announce_setup(app: FastAPI) -> None:
    """Log the first-run setup token while the instance has no users."""
    settings: Settings = app.state.settings
    if not settings.setup_token_required:
        return
    try:
        async with app.state.sessionmaker() as db:
            if await users_exist(db):
                return
    except (SQLAlchemyError, OSError):
        log.warning("Could not check whether first-run setup is done", exc_info=True)
    if settings.setup_token is not None:
        log.warning("First-run setup is open. Use the token from OPENPHOTOS_SETUP_TOKEN.")
    else:
        log.warning(
            "First-run setup is open. Setup token: %s (valid until the owner account exists)",
            app.state.setup_token,
        )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    await announce_setup(app)
    # Encryption design 5.3: check the master key before serving anything that needs it. A
    # refusal puts the API in key-error mode (see openphotos.api.keygate); it does not crash.
    await run_key_checks(app)
    yield
    await app.state.storage.aclose()
    await app.state.engine.dispose()


async def validation_errors(_: Request, exc: RequestValidationError) -> JSONResponse:
    """FastAPI's 422 body, minus the rejected input values.

    The default response echoes the value of every field that failed (and, for a missing field,
    the whole object around it), which would send submitted passwords and bucket credentials
    back in an error message.
    """
    errors = [{k: v for k, v in e.items() if k not in ("input", "ctx")} for e in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": jsonable_encoder(errors)})


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, settings.log_format)
    if settings.environment == "production" and not settings.cookie_secure:
        raise RuntimeError("OPENPHOTOS_COOKIE_SECURE=false is refused in production")
    app = FastAPI(
        title="OpenPhotos",
        version=__version__,
        description=DESCRIPTION,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )
    engine = create_engine(settings.database_url)
    app.state.settings = settings
    app.state.engine = engine
    app.state.sessionmaker = create_sessionmaker(engine)
    # One token per process. Several API processes need OPENPHOTOS_SETUP_TOKEN set explicitly.
    app.state.setup_token = (
        settings.setup_token.get_secret_value() if settings.setup_token else new_token()
    )
    # Reads OPENPHOTOS_MASTER_KEY_FILE / OPENPHOTOS_MASTER_KEY from the environment when it
    # checks, never from Settings (so the key is not held in a settings object).
    app.state.keyring = Keyring(cache_ttl=settings.key_cache_ttl_seconds)
    app.state.store = (
        None  # an override for openphotos.api.keys.get_store (tests); see app.state.storage
    )
    # The bucket the app uses: the saved connection (credentials unsealed with the master key),
    # else the OPENPHOTOS_STORAGE_* settings. Reloaded after /api/admin/storage saves.
    app.state.storage = StoreProvider(
        settings,
        app.state.sessionmaker,
        lambda: app.state.keyring.require_master(allow_unconfirmed=True),
    )
    # Per-process upload state: running hashes, rate limits, the in-memory part bound (OP-023).
    app.state.uploads = UploadRuntime(settings)
    app.add_exception_handler(RequestValidationError, validation_errors)  # type: ignore[arg-type]
    app.add_middleware(KeyGateMiddleware)
    app.add_middleware(CSRFMiddleware)
    app.include_router(health.router, prefix="/api")
    app.include_router(auth.router, prefix="/api")
    app.include_router(users.router, prefix="/api")
    app.include_router(keys.router, prefix="/api")
    app.include_router(admin_jobs.router, prefix="/api")
    app.include_router(admin_storage.router, prefix="/api")
    app.include_router(uploads.router, prefix="/api")
    return app


def run() -> None:
    settings = get_settings()
    uvicorn.run(
        "openphotos.api.main:create_app",
        factory=True,
        host=settings.host,
        port=settings.port,
        log_config=None,
        proxy_headers=True,
        forwarded_allow_ips=settings.forwarded_allow_ips,
    )
