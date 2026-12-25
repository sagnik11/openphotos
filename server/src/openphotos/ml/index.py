"""The vectors of whole libraries, opened, in the api's memory, and the comparison with them.

``refresh`` brings a library up to date. ``Stamp`` (how many rows there are and the sum of their
``seq``) comes with a statement the caller makes anyway: nothing more is read while it stays the
same. When it differs, the numbers of the rows are compared, and only new ones are read. So it does
not matter in which order transactions commit, and a deleted photo is gone from here at the next
search.

A large library arrives in batches. ``refresh`` stops at its deadline and keeps what it has, so the
next request goes on from there.

Vectors are held as float16, 1.5 KB each. All libraries together may take ``max_bytes``: whoever
was searched longest ago leaves first, and of a single library that is larger only the newest photos
are compared. After ``idle_seconds`` without a search nothing is left in memory.

No vector, and no text that was looked for, is ever logged.
"""

import asyncio
import heapq
import logging
import time
import uuid
import weakref
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, TypeVar

from sqlalchemy import BigInteger, bindparam, func, select
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession

from openphotos.crypto.errors import AuthError, FormatError
from openphotos.db.models import AssetVector
from openphotos.keys.sql import SqlKeyRepository
from openphotos.ml import vectors
from openphotos.ml.manifest import Model

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray

    from openphotos.keys.keyring import Keyring

log = logging.getLogger("openphotos.ml")
T = TypeVar("T")

MAX_BYTES = 256 * 1024 * 1024
IDLE_SECONDS = 900.0
BATCH = 2000
MERGE_FROM = 40  # so many blocks are made into one
AT_ONCE = 8192  # vectors turned into float32 at a time


@dataclass(frozen=True)
class Stamp:
    """What a library's rows in ``asset_vectors`` looked like. Equal: nothing has changed."""

    rows: int
    seqs: int  # their sum
    key_version: int


@dataclass(frozen=True)
class Block:
    """Some vectors. Never changed, so that a comparison in a thread can go on while others come."""

    seqs: "NDArray[np.int64]"
    ids: list[uuid.UUID]
    matrix: "NDArray[np.float16]"


Made = tuple["weakref.ref[Block]", object, Any]


@dataclass
class Held:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    model: str = ""
    stamp: Stamp | None = None  # of the last complete refresh
    seqs: set[int] = field(default_factory=set[int])  # read, useful or not
    blocks: list[Block] = field(default_factory=list[Block])
    made: list[Made] = field(default_factory=list[Made])  # see ``from_each``
    used: float = 0.0

    @property
    def bytes(self) -> int:
        return sum(b.matrix.nbytes for b in self.blocks)

    def drop(self) -> None:
        self.stamp, self.seqs, self.blocks, self.made = None, set(), [], []


class VectorIndex:
    def __init__(self, *, max_bytes: int = MAX_BYTES, idle_seconds: float = IDLE_SECONDS) -> None:
        self._max = max_bytes
        self._idle = idle_seconds
        self._held: dict[uuid.UUID, Held] = {}
        self._timer: asyncio.TimerHandle | None = None

    def _use(self, library_id: uuid.UUID) -> Held:
        held = self._held.setdefault(library_id, Held())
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

    def _make_room(self, mine: Held) -> None:
        others = sorted((h for h in self._held.values() if h is not mine), key=lambda h: h.used)
        for held in others:
            if self.bytes <= self._max:
                return
            if not held.lock.locked():
                held.drop()

    async def refresh(
        self,
        db: AsyncSession,
        keyring: "Keyring",
        library_id: uuid.UUID,
        stamp: Stamp,
        model: Model,
        *,
        deadline: float,
    ) -> bool:
        """Read what is new and forget what is gone, until ``deadline`` (``time.monotonic``) at
        most. Returns whether everything is here. ``db`` writes nothing: its connection goes back
        to the pool while another request reads the same library."""
        held = self._use(library_id)
        if held.lock.locked():
            await db.commit()
        async with held.lock:
            if held.model != model.model:
                held.drop()
                held.model = model.model
            if held.stamp == stamp:
                return True
            there = list(
                await db.scalars(
                    select(AssetVector.seq)
                    .where(AssetVector.library_id == library_id)
                    .order_by(AssetVector.seq.desc())
                )
            )
            room = self._max // (2 * model.dim)
            if len(there) > room:
                log.warning("more vectors than fit in memory; the newest are compared")
                del there[room:]
            gone = held.seqs - set(there)
            if gone:
                held.blocks = await asyncio.to_thread(_without, held.blocks, gone)
                held.seqs -= gone
            missing = [seq for seq in there if seq not in held.seqs]
            for start in range(0, len(missing), BATCH):
                if start and time.monotonic() > deadline:
                    return False
                await self._read(db, keyring, library_id, held, missing[start : start + BATCH],
                                 model, stamp.key_version)  # fmt: skip
                self._make_room(held)
            if len(held.blocks) > MERGE_FROM:
                held.blocks = await asyncio.to_thread(_merged, held.blocks)
            held.stamp = stamp
            return True

    async def _read(
        self,
        db: AsyncSession,
        keyring: "Keyring",
        library_id: uuid.UUID,
        held: Held,
        seqs: Sequence[int],
        model: Model,
        key_version: int,
    ) -> None:
        wanted = func.unnest(bindparam("seqs", list(seqs), ARRAY(BigInteger)))
        rows = (
            (
                await db.execute(
                    select(
                        AssetVector.seq,
                        AssetVector.asset_id,
                        AssetVector.part,
                        AssetVector.model,
                        AssetVector.vector_enc,
                    ).where(
                        AssetVector.library_id == library_id,
                        AssetVector.seq.in_(select(wanted)),
                    )
                )
            )
            .tuples()
            .all()
        )
        mine = [row for row in rows if row[3] == model.model]
        if not mine:
            held.seqs.update(row[0] for row in rows)
            return
        sealer = await vectors.sealer(
            keyring,
            SqlKeyRepository(db),
            library_id,
            [row[4] for row in mine],
            version=key_version,
        )
        block, broken = await asyncio.to_thread(open_block, sealer, mine, model.dim)
        if broken:
            log.warning("vectors that cannot be opened", extra={"count": broken})
        held.seqs.update(row[0] for row in rows)
        if block is not None:
            held.blocks = [*held.blocks, block]

    def forget(self, library_ids: Collection[uuid.UUID]) -> None:
        """These have no vectors any more."""
        for library_id in library_ids:
            self._held.pop(library_id, None)

    def clear(self) -> None:
        self._held.clear()

    def holds(self, library_id: uuid.UUID) -> bool:
        """Whether a refresh was completed, and nobody needed the room since."""
        held = self._held.get(library_id)
        return held is not None and held.stamp is not None

    def blocks(self, library_id: uuid.UUID) -> list[Block]:
        """All that is held of a library, to work with in a thread."""
        held = self._held.get(library_id)
        return list(held.blocks) if held else []

    async def from_each(
        self, library_id: uuid.UUID, what: object, work: Callable[[Block], T]
    ) -> list[T]:
        """What ``work`` makes of each block, in a thread. It is kept as long as the block, so
        nothing is computed again for vectors that stay. ``what`` says which work it is: with the
        same object, what is there is taken."""
        held = self._held.get(library_id)
        if held is None:
            return []
        blocks, out = held.blocks, list[T]()
        there = {id(block): made for ref, same, made in held.made
                 if same is what and (block := ref()) is not None}  # fmt: skip
        for block in blocks:
            known = id(block) in there
            out.append(there[id(block)] if known else await asyncio.to_thread(work, block))
        if held.blocks is blocks:
            held.made = [(weakref.ref(b), what, made) for b, made in zip(blocks, out, strict=True)]
        return out

    async def one(
        self,
        db: AsyncSession,
        keyring: "Keyring",
        library_id: uuid.UUID,
        asset_id: uuid.UUID,
        model: Model,
    ) -> "NDArray[np.float32] | None":
        """The same as ``of``, from the database."""
        import numpy as np

        rows = (
            (
                await db.execute(
                    select(
                        AssetVector.seq,
                        AssetVector.asset_id,
                        AssetVector.part,
                        AssetVector.model,
                        AssetVector.vector_enc,
                    ).where(AssetVector.asset_id == asset_id, AssetVector.model == model.model)
                )
            )
            .tuples()
            .all()
        )
        if not rows:
            return None
        repo = SqlKeyRepository(db)
        sealer = await vectors.sealer(keyring, repo, library_id, [row[4] for row in rows])
        block, _ = open_block(sealer, rows, model.dim)
        return None if block is None else block.matrix.astype(np.float32)

    def of(self, library_id: uuid.UUID, asset_id: uuid.UUID) -> "NDArray[np.float32] | None":
        """The vectors of one asset, one row each."""
        import numpy as np

        held = self._held.get(library_id)
        found = [
            block.matrix[i]
            for block in (held.blocks if held else [])
            for i, one in enumerate(block.ids)
            if one == asset_id
        ]
        return np.stack(found).astype(np.float32) if found else None

    async def nearest(
        self,
        library_ids: Collection[uuid.UUID],
        query: "NDArray[np.float32]",
        *,
        floor: float,
        limit: int,
        among: Collection[uuid.UUID] | None = None,
        apart_from: uuid.UUID | None = None,
        less: "Callable[[NDArray[np.float32]], float] | None" = None,
        less_from_all: bool = True,
    ) -> list[tuple[uuid.UUID, float]]:
        """The assets that are at least ``floor`` alike, best first. ``query`` has one vector in
        each row; an asset counts with its best pair. ``among``: only these assets. ``less`` gets
        the scores of all vectors and says what to take off each. Without ``less_from_all`` it gets
        those of ``among`` only: the others must not show in the answer in any way."""
        blocks = [b for i in library_ids if i in self._held for b in self._held[i].blocks]
        if not blocks:
            return []
        return await asyncio.to_thread(
            _nearest,
            blocks,
            query,
            floor,
            limit,
            None if among is None else set(among),
            apart_from,
            less,
            less_from_all,
        )


def open_block(
    sealer: vectors.VectorSealer,
    rows: "Sequence[tuple[int, uuid.UUID, int, str, bytes]]",
    dim: int,
) -> tuple[Block | None, int]:
    import numpy as np

    seqs: list[int] = []
    ids: list[uuid.UUID] = []
    data: list[bytes] = []
    for seq, asset_id, part, model, sealed in rows:
        try:
            opened = sealer.open(
                sealed, kind=vectors.VectorKind.ASSET, row_id=asset_id, model=model, part=part
            )
        except (AuthError, FormatError):
            continue
        if len(opened) == 2 * dim:
            seqs.append(seq)
            ids.append(asset_id)
            data.append(opened)
    broken = len(rows) - len(ids)
    if not ids:
        return None, broken
    matrix = np.frombuffer(b"".join(data), dtype="<f2").reshape(len(ids), dim)
    return Block(np.array(seqs, np.int64), ids, matrix), broken


def _without(blocks: Sequence[Block], gone: set[int]) -> list[Block]:
    import numpy as np

    out: list[Block] = []
    for block in blocks:
        keep = [i for i, seq in enumerate(block.seqs.tolist()) if seq not in gone]
        if len(keep) == len(block.ids):
            out.append(block)
        elif keep:
            at = np.array(keep, np.intp)
            out.append(Block(block.seqs[at], [block.ids[i] for i in keep], block.matrix[at]))
    return out


def _merged(blocks: Sequence[Block]) -> list[Block]:
    import numpy as np

    return [
        Block(
            np.concatenate([b.seqs for b in blocks]),
            [i for b in blocks for i in b.ids],
            np.concatenate([b.matrix for b in blocks]),
        )
    ]


def _nearest(
    blocks: Sequence[Block],
    query: "NDArray[np.float32]",
    floor: float,
    limit: int,
    among: set[uuid.UUID] | None,
    apart_from: uuid.UUID | None,
    less: "Callable[[NDArray[np.float32]], float] | None",
    less_from_all: bool,
) -> list[tuple[uuid.UUID, float]]:
    import numpy as np

    every: list[NDArray[np.float32]] = []
    for block in blocks:
        parts = [
            block.matrix[start : start + AT_ONCE].astype(np.float32) @ query.T
            for start in range(0, len(block.ids), AT_ONCE)
        ]
        every.append(np.concatenate(parts).max(axis=1))
    off = 0.0
    if less is not None:
        counted = np.concatenate(every)
        if among is not None and not less_from_all:
            counted = counted[[one in among for block in blocks for one in block.ids]]
        off = less(counted) if len(counted) else 0.0
    best: dict[uuid.UUID, float] = {}
    for block, scores in zip(blocks, every, strict=True):
        for i in np.flatnonzero(scores - off >= floor).tolist():
            asset_id, score = block.ids[i], float(scores[i]) - off
            if among is not None and asset_id not in among:
                continue
            if asset_id != apart_from and score > best.get(asset_id, -np.inf):
                best[asset_id] = score
    return heapq.nlargest(limit, best.items(), key=lambda one: one[1])
