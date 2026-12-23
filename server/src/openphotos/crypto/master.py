"""The master key: subkey derivation, the recovery-kit string, and loading from file or env.

Design sections 2.1 (master key and subkeys), 5.2 (kit string) and 5.3 (startup checks). What to
do when the key is missing or wrong for an existing instance (first run, key-error mode, MKID
comparison against ``settings``) is OP-019; this module only loads and validates the key and
reports a machine-readable ``MasterKeyError.code``.
"""

import base64
import hashlib
import logging
import os
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

from openphotos.crypto import _primitives as p
from openphotos.crypto.errors import FormatError, MasterKeyError

log = logging.getLogger("openphotos.crypto")

MASTER_KEY_LEN = 32
MKID_LEN = 8

L_MK_WRAP = b"OpenPhotos/v1/master/key-wrap"
L_MK_SECRETS = b"OpenPhotos/v1/master/secrets"
L_MK_ID = b"OpenPhotos/v1/master/key-id"
L_KIT = b"OpenPhotos/v1/recovery-kit"

KIT_PREFIX = "OPK1"
KIT_VERSION = 0x01
_KIT_B32_LEN = 60  # 37-byte payload, RFC 4648 Base32 without padding
_KIT_GROUP = 5

ENV_KEY_FILE = "OPENPHOTOS_MASTER_KEY_FILE"
ENV_KEY = "OPENPHOTOS_MASTER_KEY"
#: External key mode only: the key a master-key rotation changes to, until it is ``ENV_KEY``.
ENV_KEY_NEXT = "OPENPHOTOS_MASTER_KEY_NEXT"
_MAX_KEY_FILE_BYTES = 64 * 1024


def _kit_checksum(body: bytes) -> bytes:
    return hashlib.sha256(L_KIT + body).digest()[:4]


def kit_encode(mk: bytes) -> str:
    """``OPK1-`` and the Base32 of ``0x01 ‖ MK ‖ SHA-256(label ‖ 0x01 ‖ MK)[:4]`` in groups of 5."""
    if len(mk) != MASTER_KEY_LEN:
        raise ValueError("master key must be 32 bytes")
    body = bytes([KIT_VERSION]) + mk
    b32 = base64.b32encode(body + _kit_checksum(body)).decode("ascii").rstrip("=")
    groups = [b32[i : i + _KIT_GROUP] for i in range(0, len(b32), _KIT_GROUP)]
    return KIT_PREFIX + "-" + "-".join(groups)


def kit_decode(text: str) -> bytes:
    """Parse a kit string and return the 32-byte master key, or raise ``FormatError``.

    Case, whitespace and hyphens are ignored. The Base32 must be canonical and the version and
    32-bit checksum must match. Error messages never repeat the input.
    """
    if not text.isascii():
        raise FormatError("recovery kit string contains non-ASCII characters")
    s = "".join(text.split()).upper().replace("-", "")
    if not s.startswith(KIT_PREFIX):
        raise FormatError("not an OpenPhotos recovery kit string")
    s = s[len(KIT_PREFIX) :]
    if len(s) != _KIT_B32_LEN:
        raise FormatError("recovery kit string has the wrong length")
    try:
        payload = base64.b32decode(s + "=" * 4)
    except ValueError:  # binascii.Error is a ValueError
        raise FormatError("recovery kit string is not valid Base32") from None
    if base64.b32encode(payload).decode("ascii").rstrip("=") != s:
        raise FormatError("recovery kit string is not canonical Base32")
    body, check = payload[:33], payload[33:]
    if body[0] != KIT_VERSION:
        raise FormatError("unsupported recovery kit version")
    if _kit_checksum(body) != check:
        raise FormatError("recovery kit checksum mismatch (typo?)")
    return body[1:]


class MasterKey:
    """The instance master key and the three subkeys derived from it (design section 2.1).

    ``repr`` and ``str`` show the public key id (MKID) only. The subkeys are exposed for the
    wrapping code in this package; never log them.
    """

    __slots__ = ("_k_secrets", "_k_wrap", "_key_id")

    def __init__(self, mk: bytes) -> None:
        if len(mk) != MASTER_KEY_LEN:
            raise ValueError("master key must be 32 bytes")
        self._k_wrap = p.hkdf_sha256(mk, L_MK_WRAP)
        self._k_secrets = p.hkdf_sha256(mk, L_MK_SECRETS)
        self._key_id = p.hkdf_sha256(mk, L_MK_ID, MKID_LEN)
        # MK itself is not kept: only the subkeys are needed after this point (design 5.8).

    @classmethod
    def generate(cls) -> "tuple[MasterKey, str]":
        """A new random master key and its recovery-kit string, which is returned only here.

        Only for a brand-new instance or a master-key rotation (design sections 5.1 and 5.4).
        """
        mk = p.random_bytes(MASTER_KEY_LEN)
        return cls(mk), kit_encode(mk)

    @classmethod
    def from_kit(cls, text: str) -> "MasterKey":
        return cls(kit_decode(text))

    @property
    def key_id(self) -> bytes:
        """MKID: a public 8-byte fingerprint of the master key."""
        return self._key_id

    @property
    def key_id_hex(self) -> str:
        return self._key_id.hex()

    @property
    def k_wrap(self) -> bytes:
        """``K_wrap``: wraps library keys and the system key. Key material."""
        return self._k_wrap

    @property
    def k_secrets(self) -> bytes:
        """``K_secrets``: seals instance secrets such as bucket credentials. Key material."""
        return self._k_secrets

    def __repr__(self) -> str:
        return f"MasterKey(id={self.key_id_hex})"

    __str__ = __repr__

    def __reduce__(self) -> str | tuple[object, ...]:
        raise TypeError("MasterKey cannot be pickled")


def _parse_key_text(text: str) -> str:
    """The single kit line of a key file: blank lines and ``#`` comment lines are ignored."""
    lines = [line.strip() for line in text.splitlines()]
    lines = [line for line in lines if line and not line.startswith("#")]
    if len(lines) != 1:
        raise FormatError("expected exactly one recovery-kit line")
    return lines[0]


def _check_permissions(path: Path, mode: int) -> None:
    if os.name == "nt":
        return  # POSIX permission bits are not meaningful on Windows
    if mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise MasterKeyError(
            "master_key_permissions",
            f"The master key file at {path} is writable by other users. "
            f"Fix permissions: chmod 600 {path}",
        )
    if mode & stat.S_IROTH:
        log.warning(
            "master key file is readable by other users; consider chmod 600",
            extra={"path": str(path)},
        )


def _load_file(path: Path) -> MasterKey:
    try:
        st = path.stat()
    except FileNotFoundError:
        raise MasterKeyError(
            "master_key_missing",
            f"The master key file was not found at {path}. Restore it from your recovery kit.",
        ) from None
    except OSError as exc:
        raise MasterKeyError(
            "master_key_damaged", f"The master key file at {path} cannot be read ({exc.strerror})."
        ) from None
    if not stat.S_ISREG(st.st_mode):
        raise MasterKeyError("master_key_damaged", f"The master key path {path} is not a file.")
    _check_permissions(path, st.st_mode)
    try:
        with path.open("rb") as handle:
            raw = handle.read(_MAX_KEY_FILE_BYTES + 1)
    except OSError as exc:
        raise MasterKeyError(
            "master_key_damaged", f"The master key file at {path} cannot be read ({exc.strerror})."
        ) from None
    try:
        if len(raw) > _MAX_KEY_FILE_BYTES:
            raise FormatError("file is too large")
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise FormatError("file is not UTF-8 text") from None
        return MasterKey.from_kit(_parse_key_text(text))
    except FormatError as exc:
        raise MasterKeyError(
            "master_key_damaged",
            f"The master key file at {path} is damaged ({exc}). Restore it from your recovery kit.",
        ) from None


KeySource = Literal["file", "environment"]
KEY_SOURCE_FILE: KeySource = "file"
KEY_SOURCE_ENVIRONMENT: KeySource = "environment"


def key_source(environ: Mapping[str, str] | None = None) -> KeySource | None:
    """Where the master key is configured: ``"file"``, ``"environment"`` or ``None`` (neither,
    or both, which ``load_master_key`` refuses). Empty values count as unset."""
    env = os.environ if environ is None else environ
    file_value = env.get(ENV_KEY_FILE) or None
    inline_value = env.get(ENV_KEY) or None
    if file_value and not inline_value:
        return KEY_SOURCE_FILE
    if inline_value and not file_value:
        return KEY_SOURCE_ENVIRONMENT
    return None


def is_external(environ: Mapping[str, str] | None = None) -> bool:
    """External key mode: the key comes from ``OPENPHOTOS_MASTER_KEY`` (for example a Cloudflare
    Worker secret passed to the container) and OpenPhotos can neither write nor replace it. Key
    setup registers that key instead of generating one; a rotation changes to the key in
    ``OPENPHOTOS_MASTER_KEY_NEXT`` (``load_next_key``)."""
    return key_source(environ) == KEY_SOURCE_ENVIRONMENT


def load_next_key(environ: Mapping[str, str] | None = None) -> MasterKey | None:
    """The key in ``OPENPHOTOS_MASTER_KEY_NEXT``, or ``None`` if there is none. Only in external
    key mode; with a key file the variable means nothing. ``MasterKeyError``
    ``next_key_damaged`` when the value is not a whole kit."""
    env = os.environ if environ is None else environ
    value = (env.get(ENV_KEY_NEXT) or "").strip() or None
    if value is None or not is_external(env):
        return None
    try:
        return parse_key_value(value)
    except FormatError as exc:
        raise MasterKeyError(
            "next_key_damaged",
            f"{ENV_KEY_NEXT} is not a whole recovery kit ({exc}). Set it again exactly as "
            f"`openphotos keys init` printed it.",
        ) from None


def check_key_config(environ: Mapping[str, str] | None = None) -> None:
    """Process start: refuse a configuration that sets both key variables.

    The API and the worker call this before anything else and exit when it raises, so a
    misconfigured deployment fails at once instead of serving in key-error mode. Everything
    else (missing, damaged or wrong key) is decided by the key checks, which need the database.
    """
    env = os.environ if environ is None else environ
    if (env.get(ENV_KEY_FILE) or None) and (env.get(ENV_KEY) or None):
        raise MasterKeyError(
            "master_key_conflict", f"Set only one of {ENV_KEY_FILE} and {ENV_KEY}, not both."
        )


def parse_key_value(text: str) -> MasterKey:
    """The master key from an ``OPENPHOTOS_MASTER_KEY`` value: the recovery kit string, exactly
    as ``openphotos keys init`` prints it. Surrounding whitespace, blank lines and ``#`` comment
    lines are ignored; case and hyphens inside the kit are not significant.

    The value must be a whole kit: a wrong length, a non-canonical Base32 string, an unknown
    version or a failed 32-bit checksum all raise ``FormatError``, so a truncated, garbled or
    mistyped secret is refused instead of being loaded as some other key.
    """
    return MasterKey.from_kit(_parse_key_text(text))


def load_master_key(environ: Mapping[str, str] | None = None) -> MasterKey:
    """Load the master key from ``OPENPHOTOS_MASTER_KEY_FILE`` or ``OPENPHOTOS_MASTER_KEY``.

    On a host with a disk the file is preferred (design 2.1). ``OPENPHOTOS_MASTER_KEY`` is
    external key mode (``is_external``): platforms without a persistent disk, such as
    Cloudflare Containers, pass the kit as a secret. Empty values count as unset. Raises
    ``MasterKeyError`` with ``code``:

    * ``master_key_missing``: neither is set, or the file does not exist;
    * ``master_key_conflict``: both are set;
    * ``master_key_damaged``: unreadable, not exactly one kit line, or the kit fails to parse
      or fails its checksum;
    * ``master_key_permissions``: the file is writable by group or others (POSIX only).

    Whether a missing key means "first run" or "refuse to start" depends on the database, and is
    decided by the caller (OP-019).
    """
    env = os.environ if environ is None else environ
    file_value = env.get(ENV_KEY_FILE) or None
    inline_value = env.get(ENV_KEY) or None
    if file_value and inline_value:
        raise MasterKeyError(
            "master_key_conflict", f"Set only one of {ENV_KEY_FILE} and {ENV_KEY}, not both."
        )
    if file_value:
        return _load_file(Path(file_value))
    if inline_value:
        try:
            return parse_key_value(inline_value)
        except FormatError as exc:
            raise MasterKeyError(
                "master_key_damaged",
                f"{ENV_KEY} is damaged ({exc}). Restore it from your recovery kit.",
            ) from None
    raise MasterKeyError(
        "master_key_missing",
        f"No master key is configured. Set {ENV_KEY_FILE} to the key file, or {ENV_KEY} to the "
        f"value `openphotos keys init` printed.",
    )
