"""Key-naming rules, enforced for every adapter in one place.

Keys are a conservative subset of what S3 and GCS accept, chosen so the same key is valid on a
Windows or macOS filesystem as well:

* 1 to 1024 bytes, characters ``A-Z a-z 0-9 . _ ~ - = @ + ,`` and ``/`` as the separator
* no leading or trailing slash, no empty segment (``//``)
* no ``.`` or ``..`` segment, and no segment that ends with a dot
* each segment at most 200 characters

OpenPhotos keys are random lowercase hex under fixed prefixes (``o/ab/<uuid>``), well inside these
rules. Keys that differ only by case are different keys on S3 and GCS but collide on
case-insensitive filesystems; never rely on case to distinguish keys.
"""

import re

from openphotos.storage.errors import InvalidKey

MAX_KEY_BYTES = 1024
MAX_SEGMENT_CHARS = 200

_SEGMENT = re.compile(r"[A-Za-z0-9._~=@+,-]+")


def _check_segments(value: str, what: str, *, partial_last: bool) -> None:
    segments = value.split("/")
    for i, segment in enumerate(segments):
        last = i == len(segments) - 1
        if segment == "" and last and partial_last:
            continue  # prefix ending in "/"
        if not segment:
            raise InvalidKey(f"{what} has an empty segment")
        if segment in (".", ".."):
            raise InvalidKey(f"{what} must not contain '.' or '..' segments")
        if not _SEGMENT.fullmatch(segment):
            raise InvalidKey(f"{what} has a segment with disallowed characters")
        if len(segment) > MAX_SEGMENT_CHARS:
            raise InvalidKey(f"{what} has a segment longer than {MAX_SEGMENT_CHARS} characters")
        if segment.endswith(".") and not (last and partial_last):
            raise InvalidKey(f"{what} has a segment ending with '.'")


def validate_key(key: str) -> str:
    """Return ``key`` unchanged or raise ``InvalidKey``."""
    if not isinstance(key, str) or not key:  # pyright: ignore[reportUnnecessaryIsInstance]
        raise InvalidKey("key must be a non-empty string")
    if key.startswith("/"):
        raise InvalidKey("key must not start with '/'")
    if key.endswith("/"):
        raise InvalidKey("key must not end with '/'")
    if len(key.encode("utf-8")) > MAX_KEY_BYTES:
        raise InvalidKey(f"key is longer than {MAX_KEY_BYTES} bytes")
    _check_segments(key, "key", partial_last=False)
    return key


def validate_prefix(prefix: str) -> str:
    """Return ``prefix`` unchanged or raise ``InvalidKey``.

    A prefix is matched as a plain string prefix of the key (``"o/a"`` matches ``"o/ab/x"``). It may
    be empty, may end with ``/`` and may end mid-segment (including with a dot).
    """
    if prefix == "":
        return prefix
    if prefix.startswith("/"):
        raise InvalidKey("prefix must not start with '/'")
    if len(prefix.encode("utf-8")) > MAX_KEY_BYTES:
        raise InvalidKey(f"prefix is longer than {MAX_KEY_BYTES} bytes")
    _check_segments(prefix, "prefix", partial_last=True)
    return prefix
