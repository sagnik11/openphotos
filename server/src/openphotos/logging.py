"""Structured logging: one JSON object per line (or plain text for local development)."""

import json
import logging
import re
import sys
from collections.abc import MutableMapping
from datetime import UTC, datetime
from typing import Any
from urllib.parse import unquote

#: HTTP and storage libraries. At DEBUG they write whole requests: signed headers with the bucket's
#: access key id, tokens, response bodies. They never log below INFO, whatever our own level is.
QUIET_LIBRARIES = (
    "botocore",
    "aiobotocore",
    "boto3",
    "s3transfer",
    "aiohttp",
    "gcloud",
    "httpx",
    "httpcore",
    "urllib3",
)

_RESERVED = set(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {"message", "asctime"}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        for key, value in record.__dict__.items():
            if key not in _RESERVED:
                payload[key] = value
        return json.dumps(payload, default=str)


#: Addresses that open a file by themselves (``openphotos.agents.links``).
_SECRET_PATHS = re.compile(r"(/api/agents/files/)[^/?\s]+")


def hide_secret_paths(record: logging.LogRecord) -> bool:
    """A filter for the access log, which has the path of every request."""
    if isinstance(record.args, tuple):
        record.args = tuple(_hidden(a) if isinstance(a, str) else a for a in record.args)
    return True


def _hidden(path: str) -> str:
    hidden = _SECRET_PATHS.sub(r"\1...", path)
    # Written in another way ("/%61pi/..."), it is the same address.
    if "%" in hidden and hidden == path and _SECRET_PATHS.search(unquote(path)):
        return "/api/agents/files/..."
    return hidden


class ContextLogger(logging.LoggerAdapter[logging.Logger]):
    """Adds its own fields to those of a line. (``LoggerAdapter`` drops the line's.)"""

    def process(self, msg: Any, kwargs: MutableMapping[str, Any]) -> tuple[Any, Any]:
        kwargs["extra"] = {**(kwargs.get("extra") or {}), **(self.extra or {})}
        return msg, kwargs


def configure_logging(level: str = "INFO", fmt: str = "json") -> None:
    handler = logging.StreamHandler(sys.stderr)
    if fmt == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    access = logging.getLogger("uvicorn.access")
    if hide_secret_paths not in access.filters:
        access.addFilter(hide_secret_paths)
    for name in QUIET_LIBRARIES:
        logging.getLogger(name).setLevel(max(root.level, logging.INFO))
