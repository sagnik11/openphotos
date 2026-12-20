"""Password hashing (argon2id) and the password policy (03-architecture.md section 7).

Policy: at least 12 characters, at most 1024, no composition rules, rejected when it is a
common password, a keyboard or alphabet run, a short repeated pattern, a common word padded
with digits and symbols, or the user's own email or name. Passwords are NFKC-normalized before
hashing so the same password typed on different keyboards and platforms verifies.
"""

import re
import secrets
import unicodedata
from functools import cache

import anyio
from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError

from openphotos.auth.common_passwords import COMMON_PASSWORDS, COMMON_WORDS

MIN_LENGTH = 12
MAX_LENGTH = 1024

# argon2id parameters. OWASP Password Storage Cheat Sheet (verify against the current version):
# "m=19456 (19 MiB), t=2, p=1" is the recommended minimum configuration for argon2id. Changing
# these values is safe: existing hashes keep verifying and are rehashed at the next sign-in.
ARGON2_TIME_COST = 2
ARGON2_MEMORY_KIB = 19456
ARGON2_PARALLELISM = 1

_hasher = PasswordHasher(
    time_cost=ARGON2_TIME_COST,
    memory_cost=ARGON2_MEMORY_KIB,
    parallelism=ARGON2_PARALLELISM,
    hash_len=32,
    salt_len=16,
    type=Type.ID,
)

# Each hash takes about 19 MiB and tens of milliseconds of CPU. Hashing runs in worker threads
# (argon2-cffi releases the GIL) so it does not block the event loop, and at most this many run
# at once, so a burst of sign-in attempts cannot exhaust memory.
_limiter = anyio.CapacityLimiter(4)


class PasswordPolicyError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def normalize(password: str) -> str:
    return unicodedata.normalize("NFKC", password)


def hash_password_sync(password: str) -> str:
    return _hasher.hash(normalize(password))


def verify_password_sync(stored_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(stored_hash, normalize(password))
    except (VerificationError, InvalidHashError):
        return False


def needs_rehash(stored_hash: str) -> bool:
    try:
        return _hasher.check_needs_rehash(stored_hash)
    except InvalidHashError:
        return True


@cache
def _dummy_hash() -> str:
    return _hasher.hash(secrets.token_urlsafe(24))


async def hash_password(password: str) -> str:
    return await anyio.to_thread.run_sync(hash_password_sync, password, limiter=_limiter)


async def verify_password(stored_hash: str | None, password: str) -> bool:
    """Verify ``password``; with no stored hash, spend the same time and return False.

    Callers pass ``None`` for an unknown account so its response time matches a wrong password.
    """
    if stored_hash is None:
        dummy = await anyio.to_thread.run_sync(_dummy_hash, limiter=_limiter)
        await anyio.to_thread.run_sync(verify_password_sync, dummy, password, limiter=_limiter)
        return False
    return await anyio.to_thread.run_sync(
        verify_password_sync, stored_hash, password, limiter=_limiter
    )


_RUNS = (
    "1234567890",
    "abcdefghijklmnopqrstuvwxyz",
    "qwertyuiop",
    "asdfghjkl",
    "zxcvbnm",
    "1qaz2wsx3edc4rfv5tgb6yhn7ujm8ik9ol0p",
    "qazwsxedcrfvtgbyhnujmikolp",
)


def _is_run(value: str) -> bool:
    """True for keyboard rows and alphabet or digit runs, forwards or backwards, wrapping."""
    for run in _RUNS:
        for seq in (run * 3, run[::-1] * 3):
            if value in seq:
                return True
    return False


def _is_repeated(value: str) -> bool:
    """True when the value is a pattern of up to 4 characters repeated ("abcabcabcabc")."""
    for size in range(1, 5):
        unit = value[:size]
        if (unit * (len(value) // size + 1))[: len(value)] == value:
            return True
    return False


def check_policy(password: str, *, email: str = "", display_name: str = "") -> None:
    """Raise ``PasswordPolicyError`` when ``password`` is not acceptable."""
    value = normalize(password)
    if len(value) < MIN_LENGTH:
        raise PasswordPolicyError("password_too_short", f"Use at least {MIN_LENGTH} characters.")
    if len(value) > MAX_LENGTH:
        raise PasswordPolicyError("password_too_long", f"Use at most {MAX_LENGTH} characters.")

    compact = re.sub(r"\s+", "", value.casefold())
    letters = re.sub(r"[^a-z]", "", compact)
    personal = {
        re.sub(r"[^a-z]", "", p) for p in (email.casefold().split("@")[0], display_name.casefold())
    }
    personal = {p for p in personal if len(p) >= 4}

    if (
        compact in COMMON_PASSWORDS
        or _is_run(compact)
        or _is_repeated(compact)
        or _is_common_word(letters)
        or (len(letters) >= 4 and _is_run(letters))
        or letters in personal
    ):
        raise PasswordPolicyError(
            "password_too_common",
            "This password is too easy to guess. Try a few unrelated words.",
        )


def _is_common_word(letters: str) -> bool:
    """True when the letters are a common word, possibly repeated ("password", "dragondragon")."""
    if not letters:
        return False
    return any(
        len(letters) % len(word) == 0 and word * (len(letters) // len(word)) == letters
        for word in COMMON_WORDS
    )
