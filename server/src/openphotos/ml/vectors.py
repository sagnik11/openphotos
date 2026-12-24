"""Vectors as they are stored: unit length, float16, little endian, sealed.

``crypto.vectors`` has the format of the sealed value. A row says which library key it needs, so
``sealer`` is asked for the versions that are there.
"""

import uuid
from collections.abc import Iterable
from typing import TYPE_CHECKING

from openphotos.crypto.errors import FormatError
from openphotos.crypto.vectors import VectorKind, VectorSealer, key_version

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import ArrayLike, NDArray

    from openphotos.keys.keyring import Keyring
    from openphotos.keys.repo import KeyRepository

__all__ = ["VectorKind", "VectorSealer", "pack", "sealer", "unpack"]


def pack(vector: "ArrayLike") -> bytes:
    """Scaled to length 1. ``ValueError`` for something without a direction."""
    import numpy as np

    v = np.asarray(vector, dtype=np.float64).ravel()
    length = float(np.linalg.norm(v))
    if not np.isfinite(length) or length < 1e-9:
        raise ValueError("a vector without a direction")
    return (v / length).astype("<f2").tobytes()


def unpack(data: bytes, dim: int) -> "NDArray[np.float32]":
    import numpy as np

    if len(data) != 2 * dim:
        raise FormatError("a vector of another size")
    return np.frombuffer(data, dtype="<f2").astype(np.float32)


async def sealer(
    keyring: "Keyring",
    repo: "KeyRepository",
    library_id: uuid.UUID,
    sealed: Iterable[bytes] = (),
    *,
    version: int | None = None,
) -> VectorSealer:
    """Seals with the active key of the library and opens all of ``sealed``. ``version`` is the
    active one, if the caller has read it already (``libraries.key_version``)."""
    active = await keyring.library_kek(repo, library_id, version)
    older = {key_version(s) for s in sealed} - {active.version}
    return VectorSealer(
        active, {v: await keyring.library_kek(repo, library_id, v) for v in sorted(older)}
    )
