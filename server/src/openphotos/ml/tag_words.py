"""The words that are suggested as tags (``tag_words.json``), and their vectors (``tag_words.npy``).

A word has a key, the ``names`` that count as this tag when the user has one of them (the first is
what a new tag is called), what is looked ``for``, and the ``limit`` from which on it is suggested.
How the words and the limits were chosen: docs/design/search-and-people.md, section 11. The client
has the name to show, in ``src/i18n/locales/en.tagwords.json``.

The vectors are shipped with the code, so that no suggestion needs the model for texts. Each is what
the model says to ``for`` in the phrases of the manifest, less the mean of all the words: that is
what any word has in common with any picture. ``tests/ml/make_tag_words.py`` makes the file. The CI
job "ML models" checks it against the model, and a unit test that it belongs to the pinned one:
vectors of another model would mean nothing, and then there are no suggestions.

No word is about people, and none is there that could insult when it is wrong.
"""

import contextlib
import json
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cache, cached_property
from pathlib import Path
from typing import TYPE_CHECKING

from openphotos.ml.words import words as split

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray

WORDS = Path(__file__).with_name("tag_words.json")
VECTORS = WORDS.with_suffix(".npy")


def spelled(name: str) -> str:
    """The same for "Hot-air balloon" and "hot air balloon", for "Café" and "cafe"."""
    return " ".join(split(name))


@dataclass(frozen=True)
class Word:
    names: Sequence[str]
    look_for: str
    limit: float


@dataclass(frozen=True, eq=False)
class TagWords:
    model: str  # the one the vectors were made with, as in the manifest
    words: Mapping[str, Word]
    vectors: "NDArray[np.float32]" = field(repr=False)  # a row for each word

    @cached_property
    def keys(self) -> list[str]:
        return list(self.words)

    @cached_property
    def limits(self) -> "NDArray[np.float32]":
        import numpy as np

        return np.array([word.limit for word in self.words.values()], np.float32)

    @cached_property
    def by_name(self) -> dict[str, str]:
        """The word for each way to write it."""
        return {spelled(name): key for key, word in self.words.items() for name in word.names}


def parse(text: str) -> tuple[str, dict[str, Word]]:
    given = json.loads(text)
    return given["model"], {
        key: Word(tuple(w["names"]), w["for"], w["limit"]) for key, w in given["words"].items()
    }


def less_common(vectors: "NDArray[np.float32]") -> "NDArray[np.float32]":
    return vectors - vectors.mean(axis=0, keepdims=True)


@cache
def shipped() -> TagWords:
    import numpy as np

    model, words = parse(WORDS.read_text(encoding="utf-8"))
    return TagWords(model, words, np.load(VECTORS).astype(np.float32))


_instead: TagWords | None = None


def tag_words() -> TagWords:
    return _instead if _instead is not None else shipped()


@contextlib.contextmanager
def using(words: TagWords) -> Iterator[None]:
    """For tests: other words than the shipped ones."""
    global _instead
    before, _instead = _instead, words
    try:
        yield
    finally:
        _instead = before
