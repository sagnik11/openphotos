"""The master key file on the host: creating it, rotating it and finding its path.

The file holds the recovery-kit string on one line (design 2.1), with ``#`` comment lines that
``openphotos.crypto.master`` ignores. Rules followed here:

* a key file is only ever **created** (``O_CREAT | O_EXCL``), never overwritten or truncated;
* on POSIX it is created with mode 0600 (and ``fchmod`` to 0600 in case of an odd umask), then
  the file and its directory are ``fsync``-ed so a crash cannot leave an empty file behind;
* on Windows POSIX modes mean nothing: the file is created with default ACLs and the operator is
  told to restrict access (README, "Operator duties");
* rotation uses ``<file>.next`` (the new key until it is committed) and ``<file>.prev`` (the old
  key after the switch, until cleanup), and switches with ``os.replace`` on one filesystem.
"""

import contextlib
import logging
import os
from collections.abc import Mapping
from pathlib import Path

from openphotos.crypto.errors import FormatError
from openphotos.crypto.master import ENV_KEY, ENV_KEY_FILE, ENV_KEY_NEXT, MasterKey
from openphotos.keys.errors import KeyLifecycleError

log = logging.getLogger("openphotos.keys")

KIT_WARNING = (
    "Anyone who has this key and can read your storage bucket can see your photos. If you lose "
    "this key and your server, nobody can recover your photos: not you, not the OpenPhotos "
    "project, not your storage provider."
)
_MAX_BYTES = 64 * 1024

EXTERNAL_KEY_MESSAGE = (
    f"The master key is managed outside OpenPhotos ({ENV_KEY}, for example a Cloudflare Worker "
    f"secret), so OpenPhotos cannot write or replace it. To rotate it, make a new key with "
    f"`openphotos keys init`, save its recovery kit, and add it as a second secret named "
    f"{ENV_KEY_NEXT}. Then start the rotation in Settings > Keys. Do not change {ENV_KEY} itself "
    f"before OpenPhotos tells you to."
)


def configured_key_file(environ: Mapping[str, str]) -> Path | None:
    value = environ.get(ENV_KEY_FILE) or None
    return Path(value) if value else None


def require_key_file(environ: Mapping[str, str]) -> Path:
    """The key file path for operations that write a key (setup, rotation, restore-file).

    In external key mode (``OPENPHOTOS_MASTER_KEY``) there is no file to write: those operations
    answer 409 ``master_key_external`` (key setup registers the external key instead).
    """
    if environ.get(ENV_KEY):
        raise KeyLifecycleError("master_key_external", EXTERNAL_KEY_MESSAGE, status=409)
    path = configured_key_file(environ)
    if path is None:
        raise KeyLifecycleError(
            "master_key_file_unset",
            f"Set {ENV_KEY_FILE} to the path where the master key file should live (for example "
            f"a mounted secret such as /run/secrets/openphotos_master_key), then try again.",
        )
    return path


def next_path(path: Path) -> Path:
    return path.with_name(path.name + ".next")


def prev_path(path: Path) -> Path:
    return path.with_name(path.name + ".prev")


def _fsync_dir(directory: Path) -> None:
    if os.name == "nt":
        return  # directories cannot be opened for fsync on Windows; NTFS journals metadata
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def kit_file_text(kit: str, *, instance_id: str, master_key_id: str) -> str:
    return (
        "# OpenPhotos master key (recovery kit).\n"
        f"# Instance {instance_id}, key id {master_key_id}.\n"
        f"# {KIT_WARNING}\n"
        "# Keep a copy offline. Do not store it in the bucket or in the same backup as the "
        "database.\n"
        f"{kit}\n"
    )


def write_kit_file(path: Path, kit: str, *, instance_id: str, master_key_id: str) -> None:
    """Create ``path`` holding ``kit``. Raises ``KeyLifecycleError`` if it already exists."""
    data = kit_file_text(kit, instance_id=instance_id, master_key_id=master_key_id).encode()
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags, 0o600)
    except FileExistsError:
        raise KeyLifecycleError(
            "master_key_file_exists",
            f"A file already exists at {path}. OpenPhotos never overwrites a key file. If it "
            f"belongs to an earlier instance and you are restoring, use `openphotos backup "
            f"restore`; otherwise move it away and try again.",
        ) from None
    except OSError as exc:
        raise KeyLifecycleError(
            "master_key_file_unwritable",
            f"Cannot create the master key file at {path} ({exc.strerror}).",
        ) from None
    try:
        if os.name != "nt":
            os.fchmod(fd, 0o600)
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            view = view[written:]
        os.fsync(fd)
    except BaseException:
        os.close(fd)
        with contextlib.suppress(OSError):
            path.unlink()
        raise
    os.close(fd)
    _fsync_dir(path.parent)
    if os.name == "nt":
        log.warning(
            "master key file created without POSIX permissions (Windows); restrict its ACL to "
            "the account that runs OpenPhotos",
            extra={"path": str(path)},
        )


def read_kit_text(path: Path) -> str:
    """The single kit line of a key file (no validation beyond structure)."""
    try:
        with path.open("rb") as handle:
            raw = handle.read(_MAX_BYTES + 1)
    except FileNotFoundError:
        raise KeyLifecycleError(
            "master_key_missing", f"The master key file was not found at {path}."
        ) from None
    except OSError as exc:
        raise KeyLifecycleError(
            "master_key_damaged", f"The master key file at {path} cannot be read ({exc.strerror})."
        ) from None
    try:
        if len(raw) > _MAX_BYTES:
            raise FormatError("file is too large")
        lines = [line.strip() for line in raw.decode("utf-8-sig").splitlines()]
    except (UnicodeDecodeError, FormatError):
        raise KeyLifecycleError(
            "master_key_damaged", f"The master key file at {path} is damaged."
        ) from None
    lines = [line for line in lines if line and not line.startswith("#")]
    if len(lines) != 1:
        raise KeyLifecycleError(
            "master_key_damaged", f"The master key file at {path} is damaged (not one kit line)."
        )
    return lines[0]


def read_master_key(path: Path) -> MasterKey:
    try:
        return MasterKey.from_kit(read_kit_text(path))
    except FormatError as exc:
        raise KeyLifecycleError(
            "master_key_damaged",
            f"The master key file at {path} is damaged ({exc}). Restore it from your recovery kit.",
        ) from None


def key_id_of(path: Path) -> str | None:
    """The MKID (hex) of the key in ``path``, or ``None`` if it is missing or unreadable."""
    try:
        return read_master_key(path).key_id_hex
    except KeyLifecycleError:
        return None


def remove_key_file(path: Path) -> None:
    with contextlib.suppress(FileNotFoundError):
        path.unlink()
    _fsync_dir(path.parent)


def switch_to_next(path: Path) -> None:
    """Rotation step 3: ``<file>`` becomes ``<file>.prev`` and ``<file>.next`` becomes ``<file>``.

    Each rename is atomic on one filesystem. A crash between them leaves no file at ``path`` and
    both ``.prev`` and ``.next`` present; startup recovery finishes the switch.
    """
    nxt, prev = next_path(path), prev_path(path)
    if path.exists():
        if prev.exists():
            raise KeyLifecycleError(
                "rotation_cleanup_pending",
                f"{prev} still exists from an earlier rotation. Delete it once the newer kit is "
                f"stored safely, then retry.",
            )
        os.replace(path, prev)
    os.replace(nxt, path)
    _fsync_dir(path.parent)
