"""The model files, pinned (``manifest.json``): where they come from, their size and SHA-256.

``model`` is the name under which vectors and texts are stored. Change it when a file or the
preparation of its input changes: vectors of another name are never compared, and ``ml-backfill``
makes both again.
``settings`` has the numbers that belong to a model, such as its thresholds.

Tests put made-up models in place with ``using``.
"""

import contextlib
import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

MANIFEST = Path(__file__).with_name("manifest.json")
PREFIX = "models/"


@dataclass(frozen=True)
class ModelFile:
    url: str
    size: int
    sha256: str
    licence: str

    @property
    def key(self) -> str:
        """Its place in the bucket. Not encrypted: anybody can fetch the same file."""
        return PREFIX + self.sha256


@dataclass(frozen=True)
class Model:
    model: str
    dim: int  # of its vectors; 0: it makes none
    files: Mapping[str, ModelFile]
    settings: Mapping[str, Any] = field(default_factory=dict[str, Any])


def parse(text: str) -> dict[str, Model]:
    return {
        feature: Model(
            model=entry["model"],
            dim=entry["dim"],
            files={name: ModelFile(**f) for name, f in entry["files"].items()},
            settings=entry["settings"],
        )
        for feature, entry in json.loads(text).items()
    }


@cache
def pinned() -> Mapping[str, Model]:
    return parse(MANIFEST.read_text(encoding="utf-8"))


_instead: Mapping[str, Model] | None = None


def model(feature: str) -> Model:
    """The model of ``search``, ``people`` or ``text``."""
    return (_instead if _instead is not None else pinned())[feature]


@contextlib.contextmanager
def using(models: Mapping[str, Model]) -> Iterator[None]:
    """For tests: other models than the pinned ones."""
    global _instead
    before, _instead = _instead, models
    try:
        yield
    finally:
        _instead = before
