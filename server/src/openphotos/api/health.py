from fastapi import APIRouter

from openphotos import __version__

router = APIRouter()


@router.get("/health")
async def health() -> dict[str, str]:
    """Liveness only. It does not touch the database."""
    return {"status": "ok", "version": __version__}
