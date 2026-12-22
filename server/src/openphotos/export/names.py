"""File names for an archive that is unpacked on Windows, macOS or Linux.

A name in the database is whatever the uploading computer called the file. Before it becomes part of
a path it loses everything one of the three systems refuses or reads as something else: separators,
control and formatting characters, ``<>:"|?*``, dots and spaces at either end, and the device names
Windows reserves (``CON``, ``nul.jpg``). It is kept short enough for Windows' 260 characters and
Linux' 255 bytes with a sidecar's ending added. The JSON sidecar holds the name as it was.
"""

import re
import unicodedata

from openphotos.media.delivery import clean_download_name

MAX_CHARS = 100
MAX_BYTES = 200

_RESERVED = re.compile(r"(con|prn|aux|nul|conin\$|conout\$|com[0-9¹²³]|lpt[0-9¹²³])", re.IGNORECASE)


def _split(name: str) -> tuple[str, str]:
    """(stem, extension with its dot). A long "extension" is part of the name."""
    stem, dot, ext = name.rpartition(".")
    if not dot or not stem or len(ext) > 10:
        return name, ""
    return stem, f".{ext}"


def _short(stem: str, room_chars: int, room_bytes: int) -> str:
    stem = stem[:room_chars]
    while len(stem.encode("utf-8")) > room_bytes:
        stem = stem[:-1]
    return stem.rstrip(" .")


def safe_name(name: str, fallback: str = "file") -> str:
    """``name`` as one path segment. Never empty, never ``.`` or ``..``; the extension stays."""
    cleaned = clean_download_name(unicodedata.normalize("NFC", name), fallback).strip(" .")
    stem, ext = _split(cleaned or fallback)
    # Windows looks at what is before the first dot: "nul.tar.gz" is the device too.
    if _RESERVED.fullmatch(stem.split(".", 1)[0].rstrip()):
        stem = f"_{stem}"
    stem = _short(stem, MAX_CHARS - len(ext), MAX_BYTES - len(ext.encode("utf-8")))
    return (stem or fallback) + ext


class Names:
    """Hands out paths, each once, also for a file system that ignores case."""

    def __init__(self) -> None:
        self._taken: set[str] = set()

    def take(self, folder: str, name: str, ending: str | None = None) -> str:
        """``folder/name``, or ``name (2)`` and so on when that is taken. ``ending`` is added to a
        name that is not a file's (an album's)."""
        stem, ext = _split(safe_name(name)) if ending is None else (safe_name(name), ending)
        n = 1
        path = f"{folder}/{stem}{ext}"
        while (key := unicodedata.normalize("NFC", path).casefold()) in self._taken:
            n += 1
            path = f"{folder}/{stem} ({n}){ext}"
        self._taken.add(key)
        return path
