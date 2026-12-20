import uvicorn
from fastapi import FastAPI

from openphotos import __version__
from openphotos.api import health
from openphotos.config import Settings, get_settings
from openphotos.logging import configure_logging


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, settings.log_format)
    app = FastAPI(
        title="OpenPhotos",
        version=__version__,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
    )
    app.state.settings = settings
    app.include_router(health.router, prefix="/api")
    return app


def run() -> None:
    settings = get_settings()
    uvicorn.run(
        "openphotos.api.main:create_app",
        factory=True,
        host=settings.host,
        port=settings.port,
        log_config=None,
    )
