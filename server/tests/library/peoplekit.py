"""Made-up people for the tests: a face is a grainy square, and its colour says who it is.

The pictures go the whole way: a WebP in an encrypted preview, the sandboxed decoder, the ``faces``
job, the grouping. Only the two models are replaced, by ``detect`` and ``embed`` below.
"""

import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

import numpy as np
import pyvips
import tinyonnx
from fastapi import FastAPI
from librarykit import add_asset, run_stage

from openphotos.crypto import EncryptedStore, Role
from openphotos.db.models import StoredObject
from openphotos.ids import uuid7
from openphotos.keys.sql import SqlKeyRepository
from openphotos.ml import features, manifest
from openphotos.ml.faces_detect import Found
from openphotos.ml.faces_embed import ALIGNED_SIDE, TEMPLATE
from openphotos.ml.manifest import Model

TINY = tinyonnx.doubler()
FILE = tinyonnx.pinned(TINY)


def models(name: str = "tiny-people.1") -> dict[str, Model]:
    settings = manifest.pinned()["people"].settings
    return {"people": Model(name, 128, {"detect": FILE, "embed": FILE}, settings)}


COLOURS = {
    "ann": (220, 40, 40),
    "ben": (40, 200, 40),
    "cleo": (40, 40, 220),
    "dora": (210, 210, 40),
    "like ann": (200, 40, 200),  # somebody the server should ask about
}
WIDTH, HEIGHT = 800, 600
SIDE = 200
LEFT = (100 / WIDTH, 100 / HEIGHT, SIDE / WIDTH, SIDE / HEIGHT)
T0 = datetime(2026, 7, 1, 12, 0)

Placed = tuple[str, int, int]  # who, and the left and top pixel


def webp(*people: Placed | str) -> bytes:
    """A grey picture with these faces; without a place they stand from left to right."""
    canvas = np.full((HEIGHT, WIDTH, 3), 128, dtype=np.int16)
    grain = np.random.default_rng(7).integers(-30, 31, size=(SIDE, SIDE, 1))
    for i, one in enumerate(people):
        who, x, y = one if isinstance(one, tuple) else (one, 100 + 250 * i, 100)
        canvas[y : y + SIDE, x : x + SIDE] = np.array(COLOURS[who]) + grain
    pixels = np.clip(canvas, 0, 255).astype(np.uint8)
    image = pyvips.Image.new_from_memory(pixels.tobytes(), WIDTH, HEIGHT, 3, "uchar")
    return image.copy(interpretation="srgb").webpsave_buffer(lossless=True)


def _who(colour: Any) -> str | None:
    distance = {who: float(np.abs(np.array(c) - colour).max()) for who, c in COLOURS.items()}
    best = min(distance, key=lambda who: distance[who])
    return best if distance[best] < 25 else None


def detect(_session: Any, picture: Any, _rules: Any = None) -> list[Found]:
    """Squares of a known colour, found on a grid of 10 pixels."""
    height, width = picture.shape[:2]
    assert (width, height) == (WIDTH, HEIGHT)
    cells = picture.reshape(HEIGHT // 10, 10, WIDTH // 10, 10, 3).mean(axis=(1, 3))
    names = [[_who(cell) for cell in row] for row in cells]
    found: list[Found] = []
    n = SIDE // 10
    for y, row in enumerate(names):
        for x, who in enumerate(row):
            above = names[y - 1][x] if y else None
            if who is None or (x and row[x - 1] == who) or above == who:
                continue
            box = (x * 10 / width, y * 10 / height, n * 10 / width, n * 10 / height)
            points = np.array(box[:2]) + TEMPLATE / ALIGNED_SIDE * np.array(box[2:])
            found.append(Found(box, points, 0.95))
    return found


def embed(_session: Any, aligned: Any) -> Any:
    """Two faces of one colour have a similarity of 0.8 or more."""
    who = _who(aligned[30:80, 30:80].mean(axis=(0, 1)))
    vector = np.zeros(128, dtype=np.float32)
    if who == "like ann":
        vector[[0, 9]] = 0.52, 0.85
    elif who is not None:
        vector[list(COLOURS).index(who)] = 1
        vector[20 + int(aligned[:40].sum()) % 100] = 0.4
    else:
        vector[127] = 1
    return vector / np.linalg.norm(vector)


async def store_picture(
    app: FastAPI, library: uuid.UUID, asset_id: uuid.UUID, data: bytes, role: str = "preview2048"
) -> None:
    object_id = uuid7()
    key = f"d/{object_id.hex[-2:]}/{object_id}"
    async with app.state.sessionmaker() as db:
        kek = await app.state.keyring.library_kek(SqlKeyRepository(db), library)
        made = await EncryptedStore(app.state.store).put(
            key, data, kek=kek, role=Role.from_label(role), object_id=object_id, size=len(data)
        )
        db.add(
            StoredObject(
                id=object_id,
                library_id=library,
                asset_id=asset_id,
                role=role,
                key=key,
                bytes=made.ciphertext_bytes,
                crypto_header=made.header,
                plaintext_bytes=len(data),
                library_key_version=kek.version,
            )
        )
        await db.commit()


async def photo(
    app: FastAPI, library: uuid.UUID, *people: Placed | str, day: int = 0, **columns: Any
) -> uuid.UUID:
    columns = {"preview_status": "ready", "taken": T0 + timedelta(days=day), **columns}
    asset_id = await add_asset(app, library, **columns)
    await store_picture(app, library, asset_id, webp(*people))
    return asset_id


async def backfill(app: FastAPI) -> None:
    async with app.state.sessionmaker() as db:
        await features.arm_backfill(db)
        await db.commit()
    await run_stage(app, "ml-backfill")


async def find(app: FastAPI) -> None:
    """Looks at every new photo, then groups."""
    await backfill(app)
    await run_stage(app, "faces")
    await run_stage(app, "people-group")


async def photos(
    app: FastAPI, library: uuid.UUID, shows: Sequence[Sequence[str]]
) -> list[uuid.UUID]:
    """One photo for each of ``shows``, a day apart, looked at and grouped."""
    ids = [await photo(app, library, *people, day=i) for i, people in enumerate(shows)]
    await find(app)
    return ids
