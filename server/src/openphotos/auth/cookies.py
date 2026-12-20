"""The session cookie.

With ``cookie_secure`` (the default) the cookie is ``__Host-openphotos_session``: browsers then
only accept it over HTTPS (or on localhost), with ``Path=/`` and no ``Domain``, so a sibling
subdomain cannot set or overwrite it. Flags: ``HttpOnly`` (no script access), ``Secure``,
``SameSite=Lax``. For plain-http development (``OPENPHOTOS_COOKIE_SECURE=false``) the prefix and
``Secure`` are dropped, since browsers refuse both over http elsewhere. Only the name for the
current mode is ever read, so an unprefixed cookie cannot stand in for the prefixed one.
"""

from starlette.requests import Request
from starlette.responses import Response

from openphotos.config import Settings

SECURE_NAME = "__Host-openphotos_session"
INSECURE_NAME = "openphotos_session"


def cookie_name(settings: Settings) -> str:
    return SECURE_NAME if settings.cookie_secure else INSECURE_NAME


def read_session_cookie(request: Request, settings: Settings) -> str | None:
    return request.cookies.get(cookie_name(settings))


def set_session_cookie(response: Response, settings: Settings, token: str, max_age: int) -> None:
    response.set_cookie(
        cookie_name(settings),
        token,
        max_age=max_age,
        path="/",
        secure=settings.cookie_secure,
        httponly=True,
        samesite="lax",
    )


def clear_session_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        cookie_name(settings),
        path="/",
        secure=settings.cookie_secure,
        httponly=True,
        samesite="lax",
    )
