"""Getting a model file: from its source once, then from the bucket, checked every time.

The worker fetches a file the first time something needs it and stores it under ``models/<sha256>``.
Everything later reads it from there. Size and SHA-256 are checked over the very bytes that are
handed to the runtime, so neither the source, nor the way, nor the bucket has to be trusted.
"""

import asyncio
import hashlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from urllib.parse import urlsplit
from weakref import WeakKeyDictionary

from openphotos.ml.manifest import ModelFile
from openphotos.storage.errors import NotFound
from openphotos.storage.protocol import ObjectStore

log = logging.getLogger("openphotos.ml")

FETCH_TIMEOUT = 900.0
CHUNK = 1024 * 1024

Fetch = Callable[[ModelFile], Awaitable[bytes]]


class ModelUnavailable(Exception):
    """The model cannot be had right now. Not the fault of the photo: the job waits."""


class ModelMissing(ModelUnavailable):
    """It is not in the bucket yet."""


class ModelDamaged(ModelUnavailable):
    """The bytes are not the pinned ones."""


async def checked(file: ModelFile, chunks: AsyncIterator[bytes], where: str) -> bytes:
    data = bytearray()
    digest = hashlib.sha256()
    async for chunk in chunks:
        if len(data) + len(chunk) > file.size:
            raise ModelDamaged(f"the model file from {where} is larger than it should be")
        data += chunk
        digest.update(chunk)
    if len(data) != file.size:
        raise ModelDamaged(f"the model file from {where} has {len(data)} bytes, not {file.size}")
    if digest.hexdigest() != file.sha256:
        raise ModelDamaged(
            f"the model file from {where} has the SHA-256 {digest.hexdigest()}, not {file.sha256}"
        )
    return bytes(data)


async def fetch(file: ModelFile) -> bytes:
    """From its source, over HTTPS all the way."""
    import aiohttp

    try:
        async with (
            aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=FETCH_TIMEOUT, connect=30, sock_read=60),
                headers={"User-Agent": "openphotos-models/1"},
                trust_env=True,
            ) as session,
            session.get(file.url) as response,
        ):
            if response.status != 200:
                raise ModelUnavailable(f"the source of the model answered {response.status}")
            if any(r.url.scheme != "https" for r in (*response.history, response)):
                raise ModelUnavailable("the source of the model led to an address without TLS")
            return await checked(file, response.content.iter_chunked(CHUNK), "its source")
    except (aiohttp.ClientError, TimeoutError, OSError) as exc:
        host = urlsplit(file.url).hostname
        raise ModelUnavailable(
            f"could not fetch the model from {host}: {type(exc).__name__}"
        ) from exc


async def load(store: ObjectStore, file: ModelFile) -> bytes:
    """From the bucket. ``ModelMissing`` when it is not there, ``ModelDamaged`` when it is wrong."""
    try:
        body = await store.get(file.key)
    except NotFound:
        raise ModelMissing("the model is not in the bucket yet") from None
    return await checked(file, body, "the bucket")


async def present(store: ObjectStore, files: list[ModelFile]) -> bool:
    """Whether all are in the bucket with the right size (their content is checked on loading)."""
    found = await asyncio.gather(*(store.head(f.key) for f in files))
    return all(o is not None and o.size == f.size for f, o in zip(files, found, strict=True))


_kept: "WeakKeyDictionary[ObjectStore, set[str]]" = WeakKeyDictionary()


async def keep(store: ObjectStore, files: list[ModelFile], *, look_again: bool = False) -> None:
    """For the worker: puts into the bucket what is not there yet. It looks once in the life of the
    process, or every time with ``look_again``."""
    kept = _kept.setdefault(store, set())
    for file in files:
        if look_again or file.sha256 not in kept:
            if not await present(store, [file]):
                await obtain(store, file, source=fetch)
            kept.add(file.sha256)


async def obtain(
    store: ObjectStore,
    file: ModelFile,
    *,
    source: Fetch = fetch,
    fetching: Callable[[], Awaitable[None]] | None = None,
) -> bytes:
    """For the worker: from the bucket, or else from the source and then into the bucket.
    ``fetching`` is called before the source is asked."""
    try:
        return await load(store, file)
    except ModelMissing:
        pass
    except ModelDamaged as exc:
        log.warning("%s; fetching it again", exc)
    if fetching is not None:
        await fetching()
    data = await source(file)
    await store.put(file.key, data, size=len(data), content_type="application/octet-stream")
    log.info("model file fetched", extra={"bytes": len(data), "key": file.key})
    return data
