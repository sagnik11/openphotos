"""Words as they are compared: without case, accents and punctuation."""

import re
import unicodedata

_LIKE = str.maketrans(
    {"ł": "l", "ø": "o", "đ": "d", "ð": "d", "þ": "th", "æ": "ae", "œ": "oe", "ı": "i", "ħ": "h"}
)
_WORD = re.compile(r"[^\W_]+")


def words(text: str) -> list[str]:
    """``Größe: 1.234,50 €`` is ``grosse``, ``1``, ``234``, ``50``."""
    apart = unicodedata.normalize("NFKD", text.casefold())
    return _WORD.findall("".join(c for c in apart if not unicodedata.combining(c)).translate(_LIKE))
