"""Error responses. Every error the API raises on purpose has a stable ``code`` the client
translates (OP-020); ``message`` is an English fallback for logs and developers.

Request-shape problems keep FastAPI's standard 422 validation response.
"""

from typing import Any

from fastapi import HTTPException
from pydantic import BaseModel


class ErrorDetail(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    detail: ErrorDetail


def api_error(
    status_code: int, code: str, message: str, headers: dict[str, str] | None = None
) -> HTTPException:
    return HTTPException(
        status_code=status_code, detail={"code": code, "message": message}, headers=headers
    )


def error_responses(*status_codes: int) -> dict[int | str, dict[str, Any]]:
    """OpenAPI ``responses`` entries that document the error body for these statuses."""
    return {code: {"model": ErrorResponse} for code in status_codes}
