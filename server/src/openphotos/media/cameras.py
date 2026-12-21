"""Camera make/model normalization, so "NIKON CORPORATION" and "Nikon" are one camera."""

import re

_MAKES = {
    "nikon": "Nikon",
    "canon": "Canon",
    "sony": "Sony",
    "olympus": "Olympus",
    "om digital solutions": "OM System",
    "om system": "OM System",
    "fujifilm": "Fujifilm",
    "fuji photo film": "Fujifilm",
    "panasonic": "Panasonic",
    "leica camera ag": "Leica",
    "leica": "Leica",
    "eastman kodak": "Kodak",
    "kodak": "Kodak",
    "ricoh imaging": "Ricoh",
    "ricoh": "Ricoh",
    "pentax": "Pentax",
    "samsung": "Samsung",
    "apple": "Apple",
    "google": "Google",
    "hasselblad": "Hasselblad",
    "gopro": "GoPro",
    "dji": "DJI",
    "htc": "HTC",
    "lg electronics": "LG",
    "lge": "LG",
    "zte": "ZTE",
    "oneplus": "OnePlus",
    "xiaomi": "Xiaomi",
    "huawei": "Huawei",
    "motorola": "Motorola",
    "casio computer": "Casio",
    "sigma": "Sigma",
    "minolta": "Minolta",
    "konica minolta": "Konica Minolta",
}
_SUFFIX = re.compile(
    r"[ ,.]+(?:corporation|corp|co|ltd|inc|company|limited|gmbh)\b\.?", re.IGNORECASE
)
_SPACE = re.compile(r"\s+")


def _clean(text: str | None) -> str:
    if not text:
        return ""
    return _SPACE.sub(" ", "".join(ch for ch in text if ch.isprintable())).strip()[:200]


def normalize_make(make: str | None) -> str:
    cleaned = _clean(make)
    if not cleaned:
        return ""
    stripped = _SUFFIX.sub("", cleaned).strip(" ,.") or cleaned
    lowered = stripped.lower()
    for key, nice in _MAKES.items():
        if lowered == key or lowered.startswith(key + " "):
            return nice
    return stripped.title() if stripped.isupper() or stripped.islower() else stripped


def normalize_camera(make: str | None, model: str | None) -> tuple[str, str]:
    """(make, model): the make in its usual spelling, the model without a repeated make."""
    nice = normalize_make(make)
    name = _clean(model)
    raw_make = _clean(make).lower()
    for prefix in {raw_make, nice.lower(), _SUFFIX.sub("", raw_make).strip()}:
        if prefix and name.lower().startswith(prefix + " "):
            name = name[len(prefix) :].strip()
            break
    return nice, name


def normalize_lens(lens: str | None) -> str:
    return _clean(lens)
