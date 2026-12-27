import asyncio
import logging
import socket
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from openphotos import __version__
from openphotos.agents.connections import KeyCache
from openphotos.agents.pictures import AT_ONCE as AGENT_PICTURES_AT_ONCE
from openphotos.api import (
    admin,
    admin_jobs,
    admin_mail,
    admin_storage,
    agents,
    assets,
    dates,
    downloads,
    duplicates,
    events,
    exports,
    facets,
    health,
    imports,
    keys,
    keys_repair,
    library,
    locations,
    maps,
    me,
    ml,
    people,
    places,
    search,
    shared_library,
    shares,
    smart_albums,
    suggested_tags,
    tags,
    timeline,
    trash,
    uploads,
    usage,
)
from openphotos.api.compress import CompressMiddleware
from openphotos.api.keygate import KeyGateMiddleware, run_key_checks
from openphotos.auth.csrf import CSRF_HEADER, CSRFMiddleware
from openphotos.auth.session import SECURE_COOKIE_NAME
from openphotos.config import Settings, get_settings
from openphotos.crypto.errors import MasterKeyError
from openphotos.crypto.master import check_key_config
from openphotos.db.session import api_engine, create_reader, create_sessionmaker, pooler_warning
from openphotos.export.progress import Transfers
from openphotos.jobs.runner import listen_dsn
from openphotos.jobs.wake import WakeHeaderMiddleware
from openphotos.keys.keyring import Keyring
from openphotos.library.events import ChangeHub
from openphotos.logging import configure_logging
from openphotos.media.clips import VideoCuts
from openphotos.ml.index import VectorIndex
from openphotos.ml.photo_text import TextIndex
from openphotos.sharing import cleaning
from openphotos.storage.ciphertext_cache import open_ciphertext_cache
from openphotos.storage.runtime import StoreProvider
from openphotos.uploads.runtime import RateLimiter, UploadRuntime

log = logging.getLogger("openphotos.api")

DESCRIPTION = f"""
OpenPhotos server API.

Sign-in, sessions, invites and user management are handled by the auth service under
`/api/auth/*` (Better Auth; see `auth/README.md`). This API reads the session cookie it sets
(`{SECURE_COOKIE_NAME}`, or `openphotos.session_token` when `OPENPHOTOS_COOKIE_SECURE=false`).

Every `POST`, `PUT`, `PATCH` and `DELETE` request must send the header
`{CSRF_HEADER}: 1`, or it is refused with 403 `csrf_failed`.

Connected apps talk to `/mcp` with a token of their own (docs/design/connecting-agents.md).
"""


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # Encryption design 5.3: check the master key before serving anything that needs it. A
    # refusal puts the API in key-error mode (see openphotos.api.keygate); it does not crash.
    await run_key_checks(app)
    yield
    await app.state.events.aclose()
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
    if settings.environment == "production":
        if not settings.cookie_secure:
            raise RuntimeError("OPENPHOTOS_COOKIE_SECURE=false is refused in production")
        if settings.auth_secret is None:
            raise RuntimeError("BETTER_AUTH_SECRET must be set in production")
    elif settings.auth_secret is None:
        log.warning("BETTER_AUTH_SECRET is not set: no session cookie will be accepted")
    app = FastAPI(
        title="OpenPhotos",
        version=__version__,
        description=DESCRIPTION,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )
    if warning := pooler_warning(settings.database_url):
        log.warning(warning)
    engine = api_engine(settings)
    app.state.settings = settings
    app.state.engine = engine
    app.state.sessionmaker = create_sessionmaker(engine)
    app.state.reader = create_reader(engine)  # for routes marked ``reads_only``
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
    # Local ciphertext cache for small derivatives; None (off) unless a directory is configured.
    app.state.ciphertext_cache = open_ciphertext_cache(settings)
    # Per-process upload state: running hashes, rate limits, the in-memory part bound (OP-023).
    app.state.uploads = UploadRuntime(settings)
    # Per-process limit on share creation (SHR-5), per user.
    app.state.share_limiter = RateLimiter()
    app.state.mail_limiter = RateLimiter()  # the owner's test mails
    # The vectors and texts of the libraries that were searched lately, and the limit on searches,
    # per user.
    app.state.vector_index = VectorIndex()
    app.state.text_index = TextIndex()
    app.state.search_limiter = RateLimiter()
    # Connected apps: the public keys of their tokens, the limits per connection, and how many
    # answers with pictures are made at once.
    app.state.agent_keys = KeyCache()
    app.state.agent_limiter = RateLimiter()
    app.state.agent_pictures = asyncio.Semaphore(AGENT_PICTURES_AT_ONCE)
    # Two that count: a clip keeps its turn until its last byte is sent, and a slow download must
    # not stand in the way of somebody who only wants to look.
    app.state.agent_looks = VideoCuts(settings)
    app.state.agent_clips = VideoCuts(settings)
    # How many originals may be checked for a location at once while a download waits (OP-063).
    app.state.location_checks = asyncio.Semaphore(cleaning.AT_ONCE)
    # How far this process got with sending each part of an export (OP-064).
    app.state.exports = Transfers()
    # Bundled world basemap and the bucket's map manifest (OP-044).
    app.state.maps = maps.MapsRuntime(settings)
    # Live updates (OP-030): one LISTEN connection, opened with the first /api/events stream.
    app.state.events = ChangeHub(
        listen_dsn(settings.database_url), on_keys=lambda: app.state.keyring.announce()
    )
    app.add_exception_handler(RequestValidationError, validation_errors)  # type: ignore[arg-type]
    app.add_middleware(CompressMiddleware)
    app.add_middleware(KeyGateMiddleware)
    app.add_middleware(CSRFMiddleware)
    if settings.worker_sleep == "on":
        app.add_middleware(WakeHeaderMiddleware)
    app.include_router(agents.root)  # /mcp and /.well-known/oauth-...
    app.include_router(agents.router, prefix="/api")
    app.include_router(health.router, prefix="/api")
    app.include_router(me.router, prefix="/api")
    app.include_router(admin.router, prefix="/api")
    app.include_router(keys.router, prefix="/api")
    app.include_router(keys_repair.router, prefix="/api")
    app.include_router(admin_jobs.router, prefix="/api")
    app.include_router(admin_mail.router, prefix="/api")
    app.include_router(admin_storage.router, prefix="/api")
    app.include_router(maps.router, prefix="/api")
    app.include_router(maps.admin_router, prefix="/api")
    app.include_router(uploads.router, prefix="/api")
    # Before the media routes: /api/assets/query, /trash and /restore are not asset ids.
    app.include_router(library.router, prefix="/api")
    app.include_router(dates.router, prefix="/api")
    app.include_router(locations.router, prefix="/api")
    app.include_router(timeline.router, prefix="/api")
    app.include_router(facets.router, prefix="/api")
    app.include_router(places.router, prefix="/api")
    app.include_router(trash.router, prefix="/api")
    app.include_router(usage.router, prefix="/api")
    app.include_router(shares.router, prefix="/api")
    app.include_router(shared_library.router, prefix="/api")
    app.include_router(downloads.router, prefix="/api")
    app.include_router(exports.router, prefix="/api")
    app.include_router(imports.router, prefix="/api")
    app.include_router(duplicates.router, prefix="/api")
    app.include_router(smart_albums.router, prefix="/api")
    app.include_router(ml.router, prefix="/api")
    app.include_router(ml.photos, prefix="/api")  # before /api/assets/{id}/{variant}
    app.include_router(search.router, prefix="/api")
    app.include_router(events.router, prefix="/api")
    app.include_router(people.router, prefix="/api")  # before /api/assets/{id}/{variant}
    app.include_router(tags.router, prefix="/api")  # this one too
    app.include_router(suggested_tags.router, prefix="/api")
    app.include_router(assets.router, prefix="/api")
    return app


# How long open connections get to finish once shutdown starts, before uvicorn cancels them.
SHUTDOWN_GRACE_SECONDS = 5


class GracefulServer(uvicorn.Server):
    """uvicorn waits for open connections before it runs the lifespan shutdown, so an open
    Server-Sent Events stream (which never ends by itself) would hold the shutdown until the
    process manager kills it. The streams are told to finish first."""

    def __init__(self, config: uvicorn.Config, hub: ChangeHub) -> None:
        super().__init__(config)
        self._hub = hub

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        self._hub.close()
        await super().shutdown(sockets)


EXIT_KEY_ERROR = 3


def run() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_format)
    try:
        # Both key variables set is a configuration error: stop here rather than serve.
        check_key_config()
    except MasterKeyError as exc:
        log.error("refusing to start (%s): %s", exc.code, exc)
        sys.exit(EXIT_KEY_ERROR)
    app = create_app(settings)
    config = uvicorn.Config(
        app,
        host=settings.host,
        port=settings.port,
        log_config=None,
        proxy_headers=True,
        forwarded_allow_ips=settings.forwarded_allow_ips,
        timeout_graceful_shutdown=SHUTDOWN_GRACE_SECONDS,
    )
    GracefulServer(config, app.state.events).run()
