"""Makes the vectors of the suggested tags anew: ``src/openphotos/ml/tag_words.npy``, from what is
looked for in ``tag_words.json``. Needed after a change of the words or of the model.

    uv run python tests/ml/make_tag_words.py

It downloads the model for texts (110 MB) into memory. The limits belong to the vectors: with
another model, or with words added or taken away, they have to be measured again, as
docs/design/search-and-people.md says in section 11.
"""

import asyncio
from typing import TYPE_CHECKING

import numpy as np

from openphotos.ml import files, manifest
from openphotos.ml.search import embed_text
from openphotos.ml.sessions import Sessions
from openphotos.ml.tag_words import VECTORS, WORDS, less_common, parse
from openphotos.storage import MemoryStore

if TYPE_CHECKING:
    from numpy.typing import NDArray

    from openphotos.ml.manifest import Model
    from openphotos.storage import ObjectStore


async def make(store: "ObjectStore", model: "Model", sessions: Sessions) -> "NDArray[np.float32]":
    """A row for each word of the file, by a model that is in the store."""
    _, words = parse(WORDS.read_text(encoding="utf-8"))
    rows = [(await embed_text(store, model, w.look_for, sessions))[0] for w in words.values()]
    return less_common(np.stack(rows))


async def main() -> None:
    model = manifest.pinned()["search"]
    store = MemoryStore()
    await files.keep(store, [model.files["text"], model.files["tokenizer"]])
    made = await make(store, model, Sessions())
    np.save(VECTORS, made.astype("<f2"))
    print(f"{VECTORS}: {made.shape}, for {model.model}")


if __name__ == "__main__":
    asyncio.run(main())
