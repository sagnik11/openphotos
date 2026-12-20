"""Helpers shared by the key-lifecycle tests."""

import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from openphotos.crypto.master import ENV_KEY, ENV_KEY_FILE, kit_decode
from openphotos.keys import lifecycle
from openphotos.keys.keyring import Keyring
from openphotos.keys.kit import kit_groups
from openphotos.keys.repo import KeyRepository


class Harness:
    """A repository plus the ways a test needs to seed rows that are not key rows."""

    repo: KeyRepository

    async def add_library(self) -> uuid.UUID:
        raise NotImplementedError

    async def add_credentials(self, blob: bytes | None) -> uuid.UUID:
        raise NotImplementedError

    async def credentials(self) -> list[tuple[uuid.UUID, bytes | None]]:
        rows = await self.repo.sealed_credentials()
        await self.repo.rollback()
        return rows

    async def setting(self, key: str) -> Any:
        value = await self.repo.get_setting(key)
        await self.repo.rollback()
        return value

    async def audit_actions(self) -> list[str]:
        raise NotImplementedError


@dataclass
class Env:
    """An isolated process environment with a key file path in a temporary directory."""

    key_file: Path
    values: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.values.setdefault(ENV_KEY_FILE, str(self.key_file))

    @property
    def mapping(self) -> Mapping[str, str]:
        return self.values

    def inline(self, kit: str) -> None:
        self.values.pop(ENV_KEY_FILE, None)
        self.values[ENV_KEY] = kit


def answers_for(kit: str, groups: tuple[int, int]) -> list[str]:
    g = kit_groups(kit)
    return [g[groups[0] - 1], g[groups[1] - 1]]


def wrong_answers(kit: str, groups: tuple[int, int]) -> list[str]:
    right = answers_for(kit, groups)
    return [right[0], ("A" if right[1][0] != "A" else "B") + right[1][1:]]


async def setup_and_confirm(
    keyring: Keyring, repo: KeyRepository, *, store: Any = None
) -> lifecycle.KitIssued:
    issued = await lifecycle.setup_keys(keyring, repo, actor_id=None)
    await lifecycle.confirm_kit(
        keyring,
        repo,
        answers_for(issued.kit, issued.challenge.groups),
        actor_id=None,
        store=store,
    )
    return issued


def master_bytes(kit: str) -> bytes:
    return kit_decode(kit)
