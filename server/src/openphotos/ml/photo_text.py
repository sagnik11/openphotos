"""What was read in photos (``asset_texts``): sealed for the database, opened, and looked through.

It can hold account numbers and passwords, so the database never sees it, no log and no error has
any of it, and nobody but the owner of the library gets it. It is sealed like a vector
(``crypto.vectors``). To find a word the api opens the texts of the caller's own library and keeps
their words in its memory: ``TextIndex``, which is brought up to date like ``ml.index``.
"""

import asyncio
import logging
import re
import sys
import time
import uuid
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from sqlalchemy import BigInteger, bindparam, func, select
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.crypto.errors import AuthError, FormatError
from openphotos.crypto.vectors import VectorKind, VectorSealer
from openphotos.db.models import AssetText
from openphotos.keys.sql import SqlKeyRepository
from openphotos.ml import vectors
from openphotos.ml.index import IDLE_SECONDS, Stamp
from openphotos.ml.words import words

if TYPE_CHECKING:
    from openphotos.keys.keyring import Keyring

log = logging.getLogger("openphotos.ml")

MAX_BYTES = 64 * 1024 * 1024
BATCH = 2000


def seal(sealer: VectorSealer, asset_id: uuid.UUID, model: str, lines: Sequence[str]) -> bytes:
    """``lines`` must not be empty: a photo without text has a row without a value."""
    data = "\n".join(lines).encode()
    return sealer.seal(data, kind=VectorKind.TEXT, row_id=asset_id, model=model)


def _open(sealer: VectorSealer, asset_id: uuid.UUID, model: str, sealed: bytes) -> str | None:
    try:
        return sealer.open(sealed, kind=VectorKind.TEXT, row_id=asset_id, model=model).decode()
    except (AuthError, FormatError, UnicodeDecodeError):
        return None


async def texts_of(
    db: AsyncSession, keyring: "Keyring", library_id: uuid.UUID, asset_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, str]:
    """The text of those of these photos that have some. Only photos of this library."""
    rows = (
        (
            await db.execute(
                select(AssetText.asset_id, AssetText.model, AssetText.text_enc).where(
                    AssetText.library_id == library_id,
                    AssetText.asset_id.in_(list(asset_ids)),
                    AssetText.text_enc.is_not(None),
                )
            )
        )
        .tuples()
        .all()
    )
    found = [(asset_id, model, sealed) for asset_id, model, sealed in rows if sealed is not None]
    if not found:
        return {}
    sealer = await vectors.sealer(
        keyring, SqlKeyRepository(db), library_id, [sealed for *_, sealed in found]
    )
    opened = {i: _open(sealer, i, model, sealed) for i, model, sealed in found}
    return {i: text for i, text in opened.items() if text is not None}


# --- Finding words ------------------------------------------------------------------------------

# Written without spaces between the words, so what is looked for may stand anywhere.
_UNSPACED = re.compile("[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]")


def searchable(text: str) -> str:
    return f" {' '.join(words(text))} "


def _needles(text: str) -> list[str]:
    """What must all be in ``searchable``: whole words or their beginnings. One letter alone is only
    a whole word."""
    return [
        word if _UNSPACED.search(word) else f" {word} " if len(word) == 1 else f" {word}"
        for word in dict.fromkeys(words(text))
    ]


@dataclass
class _Held:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    stamp: Stamp | None = None  # of the last complete refresh
    photos: dict[int, tuple[uuid.UUID, str]] = field(  # by ``seq``
        default_factory=dict[int, tuple[uuid.UUID, str]], repr=False
    )
    bytes: int = 0
    used: float = 0.0

    def put(self, seq: int, asset_id: uuid.UUID, text: str) -> None:
        self.photos[seq] = asset_id, text
        self.bytes += sys.getsizeof(text)

    def forget(self, seqs: Iterable[int]) -> None:
        for seq in list(seqs):
            self.bytes -= sys.getsizeof(self.photos.pop(seq)[1])

    def drop(self) -> None:
        self.stamp, self.photos, self.bytes = None, {}, 0


class TextIndex:
    """The words in the photos of the libraries that were searched lately."""

    def __init__(self, *, max_bytes: int = MAX_BYTES, idle_seconds: float = IDLE_SECONDS) -> None:
        self._max = max_bytes
        self._idle = idle_seconds
        self._held: dict[uuid.UUID, _Held] = {}
        self._timer: asyncio.TimerHandle | None = None

    def _use(self, library_id: uuid.UUID) -> _Held:
        held = self._held.setdefault(library_id, _Held())
        held.used = time.monotonic()
        if self._timer is None:
            self._timer = asyncio.get_running_loop().call_later(self._idle, self._sweep)
        return held

    def _sweep(self) -> None:
        self._timer = None
        now = time.monotonic()
        for library_id, held in list(self._held.items()):
            if now - held.used >= self._idle and not held.lock.locked():
                del self._held[library_id]
        if self._held:
            self._timer = asyncio.get_running_loop().call_later(self._idle, self._sweep)

    @property
    def bytes(self) -> int:
        return sum(h.bytes for h in self._held.values())

    def _full(self, mine: _Held) -> bool:
        """Others make room first. True: ``mine`` alone is too large, and lost its oldest."""
        for held in sorted((h for h in self._held.values() if h is not mine), key=lambda h: h.used):
            if self.bytes <= self._max:
                break
            if not held.lock.locked():
                held.drop()
        if mine.bytes <= self._max:
            return False
        for seq in sorted(mine.photos):
            if mine.bytes <= self._max:
                break
            mine.forget([seq])
        return True

    def clear(self) -> None:
        self._held.clear()

    async def refresh(
        self,
        db: AsyncSession,
        keyring: "Keyring",
        library_id: uuid.UUID,
        stamp: Stamp,
        *,
        deadline: float,
    ) -> bool:
        """As ``VectorIndex.refresh``: read what is new, the newest first, until ``deadline``.
        Returns whether everything is here."""
        held = self._use(library_id)
        if held.lock.locked():
            await db.commit()
        async with held.lock:
            if held.stamp == stamp:
                return True
            there = list(
                await db.scalars(
                    select(AssetText.seq)
                    .where(AssetText.library_id == library_id, AssetText.text_enc.is_not(None))
                    .order_by(AssetText.seq.desc())
                )
            )
            held.forget(held.photos.keys() - set(there))
            missing = [seq for seq in there if seq not in held.photos]
            for start in range(0, len(missing), BATCH):
                if start and time.monotonic() > deadline:
                    return False
                await self._read(db, keyring, library_id, held, missing[start : start + BATCH],
                                 stamp.key_version)  # fmt: skip
                if self._full(held):
                    log.warning("more text than fits in memory; the newest is searched")
                    break
            held.stamp = stamp
            return True

    async def _read(
        self,
        db: AsyncSession,
        keyring: "Keyring",
        library_id: uuid.UUID,
        held: _Held,
        seqs: Sequence[int],
        key_version: int,
    ) -> None:
        wanted = func.unnest(bindparam("seqs", list(seqs), ARRAY(BigInteger)))
        rows = (
            (
                await db.execute(
                    select(
                        AssetText.seq, AssetText.asset_id, AssetText.model, AssetText.text_enc
                    ).where(AssetText.library_id == library_id, AssetText.seq.in_(select(wanted)))
                )
            )
            .tuples()
            .all()
        )
        found = [(n, i, model, sealed) for n, i, model, sealed in rows if sealed is not None]
        if not found:
            return
        sealer = await vectors.sealer(
            keyring,
            SqlKeyRepository(db),
            library_id,
            [sealed for *_, sealed in found],
            version=key_version,
        )

        def opened() -> list[tuple[int, uuid.UUID, str | None]]:
            out: list[tuple[int, uuid.UUID, str | None]] = []
            for seq, asset_id, model, sealed in found:
                text = _open(sealer, asset_id, model, sealed)
                out.append((seq, asset_id, None if text is None else searchable(text)))
            return out

        broken = 0
        for seq, asset_id, text in await asyncio.to_thread(opened):
            broken += text is None
            held.put(seq, asset_id, text or "")  # so that a broken one is not read again
        if broken:
            log.warning("texts that cannot be opened", extra={"count": broken})

    async def find(self, library_id: uuid.UUID, text: str) -> list[uuid.UUID]:
        """The photos with all the words of ``text``, or words that begin with them."""
        held, needles = self._held.get(library_id), _needles(text)
        if held is None or not needles:
            return []
        photos = list(held.photos.values())
        return await asyncio.to_thread(
            lambda: [i for i, there in photos if all(needle in there for needle in needles)]
        )
