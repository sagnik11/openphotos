"""How SigLIP wants its input: the picture squashed to 224 x 224, the text as 64 tokens.

The same steps as its published preprocessing (``preprocessor_config.json`` and the text
canonicalisation of the model's authors): colours from -1 to 1, lower case, no punctuation, padded
with ``</s>``. Change ``model`` in the manifest when anything here changes.
"""

import string
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from openphotos.media.sandbox import Picture

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray

SIDE = 224
TOKENS = 64
END = 1  # </s>, which is also the padding
_NO_PUNCTUATION = str.maketrans("", "", string.punctuation)


def pixel_values(pictures: Sequence[Picture]) -> "NDArray[np.float32]":
    import numpy as np

    raw = np.frombuffer(b"".join(p.rgb for p in pictures), np.uint8)
    values = raw.reshape(len(pictures), SIDE, SIDE, 3).astype(np.float32)
    return np.ascontiguousarray((values / 127.5 - 1.0).transpose(0, 3, 1, 2))


def plain(text: str) -> str:
    return " ".join(text.lower().translate(_NO_PUNCTUATION).split())


def input_ids(tokenizer: Any, texts: Sequence[str]) -> "NDArray[np.int64]":
    """``tokenizer`` is a ``tokenizers.Tokenizer``."""
    import numpy as np

    out = np.full((len(texts), TOKENS), END, np.int64)
    for row, text in zip(out, texts, strict=True):
        ids = [i for i in tokenizer.encode(plain(text), add_special_tokens=False).ids if i != END]
        ids = ids[: TOKENS - 1]
        row[: len(ids)] = ids
    return out
