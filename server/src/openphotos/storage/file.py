"""Filesystem ``ObjectStore`` for tests and local development. Refused in production.

On-disk layout under ``root``::

    objects/d_<dir>/d_<dir>/f_<name>      object bytes
    meta/d_<dir>/d_<dir>/f_<name>.json    {"etag", "content_type"}
    tmp/<uuid>                            staging for atomic writes
    uploads/<upload id>/                  multipart staging: upload.json and part-NNNNN-<etag>

Directory and file names get different prefixes (``d_`` and ``f_``) so that the keys ``a`` and
``a/b`` can both exist, as they can on S3.

Guarantees and limits (it is a test adapter, not a storage engine):

* Writes are staged in ``tmp/`` and moved into place with ``os.replace``, so a reader sees the old
  or the new object, never a partial one. Data is not fsynced.
* Writers are serialised by an in-process lock. There is no cross-process locking: point one server
  process at a root.
* ``get`` reopens the file for every chunk instead of holding a handle. Windows refuses to replace
  or delete a file that is open, so a long-lived read handle would make concurrent puts fail. The
  price is that a stream is not a snapshot: if the object is replaced mid-read the rest comes from
  the new bytes.
* Replace and delete retry briefly on Windows sharing violations.
* ETags are the MD5 of the content (``<md5 of part md5s>-<n>`` after a multipart upload), as on S3.
* Keys that differ only by case collide on case-insensitive filesystems.
"""

import contextlib
import json
import os
import shutil
import sys
import time
import uuid
from collections.abc import AsyncIterator, Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeVar

import anyio
from anyio import to_thread

from openphotos.storage import _common as c
from openphotos.storage.errors import (
    NotFound,
    NotSupported,
    PermissionDenied,
    PreconditionFailed,
    StorageError,
    StorageUnavailable,
)
from openphotos.storage.keys import validate_key, validate_prefix
from openphotos.storage.types import Body, ByteRange, ObjectInfo, Page, PartRef

T = TypeVar("T")

_DIR = "d_"
_FILE = "f_"
_WIN_SHARING_ERRORS = (5, 32, 33)  # access denied, sharing violation, lock violation
_RETRY_DELAYS = [0.01 * 2**i for i in range(8)]  # about 2.5 s in total


def _retry_win(fn: Callable[[], T]) -> T:
    """Run a filesystem call, retrying briefly when Windows reports the file is in use."""
    for delay in [*_RETRY_DELAYS, None]:
        try:
            return fn()
        except PermissionError as exc:
            if sys.platform != "win32" or getattr(exc, "winerror", None) not in _WIN_SHARING_ERRORS:
                raise PermissionDenied(f"filesystem permission error: {exc.strerror}") from exc
            if delay is None:
                raise StorageUnavailable("file is in use by another process") from exc
            time.sleep(delay)
    raise AssertionError("unreachable")  # pragma: no cover


def _read_at(path: Path, offset: int, length: int) -> bytes:
    with path.open("rb") as handle:
        handle.seek(offset)
        return handle.read(length)


class FileStore:
    def __init__(self, root: str | Path) -> None:
        resolved = Path(root).resolve()
        if sys.platform == "win32" and not str(resolved).startswith("\\\\"):
            # Extended-length prefix: keys of up to 1024 bytes exceed the 260 character MAX_PATH.
            resolved = Path("\\\\?\\" + str(resolved))
        self.root = resolved
        self._objects = self.root / "objects"
        self._meta = self.root / "meta"
        self._tmp = self.root / "tmp"
        self._uploads = self.root / "uploads"
        for directory in (self._objects, self._meta, self._tmp, self._uploads):
            directory.mkdir(parents=True, exist_ok=True)
        self._lock = anyio.Lock()

    # -- paths -------------------------------------------------------------------------------

    @staticmethod
    def _rel(key: str) -> Path:
        *dirs, leaf = key.split("/")
        return Path(*[_DIR + d for d in dirs], _FILE + leaf)

    def _data_path(self, key: str) -> Path:
        return self._objects / self._rel(key)

    def _meta_path(self, key: str) -> Path:
        path = self._meta / self._rel(key)
        return path.with_name(path.name + ".json")

    def _new_tmp(self) -> Path:
        return self._tmp / uuid.uuid4().hex

    # -- metadata ----------------------------------------------------------------------------

    def _info_sync(self, key: str) -> ObjectInfo | None:
        try:
            st = self._data_path(key).stat()
        except (FileNotFoundError, NotADirectoryError):
            return None
        etag = f"w{st.st_mtime_ns:x}-{st.st_size:x}"  # fallback if the sidecar is missing
        content_type: str | None = None
        try:
            meta = json.loads(self._meta_path(key).read_text(encoding="utf-8"))
            if meta.get("size") == st.st_size:
                etag = meta["etag"]
                content_type = meta.get("content_type")
        except (FileNotFoundError, ValueError, KeyError):
            pass
        modified = datetime.fromtimestamp(st.st_mtime, UTC)
        return ObjectInfo(key, st.st_size, etag, modified, content_type)

    def _commit_sync(
        self, key: str, staged: Path, etag: str, content_type: str | None, if_absent: bool
    ) -> ObjectInfo:
        """Move a staged file into place. Callers hold ``self._lock``."""
        data_path = self._data_path(key)
        meta_path = self._meta_path(key)
        try:
            if if_absent and data_path.exists():
                raise PreconditionFailed(f"{key} already exists")
            data_path.parent.mkdir(parents=True, exist_ok=True)
            meta_path.parent.mkdir(parents=True, exist_ok=True)
            meta = {"etag": etag, "content_type": content_type, "size": staged.stat().st_size}
            meta_tmp = self._new_tmp()
            meta_tmp.write_text(json.dumps(meta), encoding="utf-8")
            _retry_win(lambda: os.replace(staged, data_path))
            _retry_win(lambda: os.replace(meta_tmp, meta_path))
        except BaseException:
            staged.unlink(missing_ok=True)
            raise
        info = self._info_sync(key)
        assert info is not None  # noqa: S101 - we just wrote it, under the lock
        return info

    async def _commit(
        self, key: str, staged: Path, etag: str, content_type: str | None, if_absent: bool = False
    ) -> ObjectInfo:
        async with self._lock:
            return await self._run(self._commit_sync, key, staged, etag, content_type, if_absent)

    @staticmethod
    async def _run(fn: Callable[..., T], *args: Any) -> T:
        try:
            return await to_thread.run_sync(fn, *args)
        except StorageError:
            raise
        except FileNotFoundError as exc:
            raise NotFound("file vanished during the operation") from exc
        except PermissionError as exc:
            raise PermissionDenied(f"filesystem permission error: {exc.strerror}") from exc
        except OSError as exc:
            raise StorageUnavailable(f"filesystem error: {exc.strerror or exc}") from exc

    # -- objects -----------------------------------------------------------------------------

    async def put(
        self,
        key: str,
        body: Body,
        *,
        size: int | None = None,
        content_type: str | None = None,
        if_absent: bool = False,
    ) -> ObjectInfo:
        validate_key(key)
        staged = self._new_tmp()
        digest = c.md5()
        total = 0
        try:
            async with await anyio.open_file(staged, "wb") as out:
                async for chunk in c.iter_body(body):
                    digest.update(chunk)
                    total += len(chunk)
                    await out.write(chunk)
            c.check_size(size, total)
        except BaseException:
            await self._run(lambda: staged.unlink(missing_ok=True))
            raise
        return await self._commit(key, staged, digest.hexdigest(), content_type, if_absent)

    async def get(self, key: str, *, byte_range: ByteRange | None = None) -> AsyncIterator[bytes]:
        validate_key(key)
        info = await self._run(self._info_sync, key)
        if info is None:
            raise NotFound(key)
        start, stop = byte_range.resolve(info.size) if byte_range else (0, info.size)
        return self._stream(self._data_path(key), start, stop)

    async def _stream(self, path: Path, start: int, stop: int) -> AsyncIterator[bytes]:
        offset = start
        while offset < stop:
            chunk = await self._run(_read_at, path, offset, min(c.CHUNK_SIZE, stop - offset))
            if not chunk:
                return  # object shrank under us
            offset += len(chunk)
            yield chunk

    async def head(self, key: str) -> ObjectInfo | None:
        validate_key(key)
        return await self._run(self._info_sync, key)

    async def exists(self, key: str) -> bool:
        return await self.head(key) is not None

    def _delete_sync(self, keys: Sequence[str]) -> None:
        for key in keys:
            for path in (self._data_path(key), self._meta_path(key)):
                with contextlib.suppress(FileNotFoundError, NotADirectoryError):
                    _retry_win(path.unlink)

    async def delete(self, keys: Sequence[str]) -> None:
        for key in keys:
            validate_key(key)
        async with self._lock:
            await self._run(self._delete_sync, keys)

    async def copy(self, src: str, dst: str) -> ObjectInfo:
        validate_key(src)
        validate_key(dst)
        info = await self._run(self._info_sync, src)
        if info is None:
            raise NotFound(src)
        staged = self._new_tmp()
        try:
            await self._run(shutil.copyfile, self._data_path(src), staged)
        except BaseException:
            await self._run(lambda: staged.unlink(missing_ok=True))
            raise
        return await self._commit(dst, staged, info.etag, info.content_type)

    # -- listing -----------------------------------------------------------------------------

    def _keys_sync(self, prefix: str) -> list[str]:
        keys: list[str] = []
        base_len = len(self._objects.parts)
        for dirpath, _dirs, files in os.walk(self._objects):
            rel = Path(dirpath).parts[base_len:]
            head = [part.removeprefix(_DIR) for part in rel]
            for name in files:
                if name.startswith(_FILE):
                    key = "/".join([*head, name.removeprefix(_FILE)])
                    if key.startswith(prefix):
                        keys.append(key)
        keys.sort()
        return keys

    def _page_sync(self, prefix: str, cursor: str | None, limit: int) -> Page:
        keys = [k for k in self._keys_sync(prefix) if not cursor or k > cursor]
        items: list[ObjectInfo] = []
        more = False
        for key in keys:
            info = self._info_sync(key)
            if info is None:
                continue  # deleted while listing
            if len(items) == limit:
                more = True
                break
            items.append(info)
        return Page(items, items[-1].key if more else None)

    def list(self, prefix: str = "", *, page_size: int = 1000) -> AsyncIterator[ObjectInfo]:
        return c.paginate(self.list_page, prefix, page_size)

    async def list_page(
        self, prefix: str = "", *, cursor: str | None = None, limit: int = 1000
    ) -> Page:
        validate_prefix(prefix)
        c.check_limit(limit)
        return await self._run(self._page_sync, prefix, cursor, limit)

    # -- multipart ---------------------------------------------------------------------------

    def _upload_dir(self, key: str, upload_id: str) -> Path | None:
        """Directory of a live upload for ``key``, or ``None`` (also for malformed ids)."""
        if len(upload_id) != 32 or any(ch not in "0123456789abcdef" for ch in upload_id):
            return None
        directory = self._uploads / upload_id
        try:
            meta = json.loads((directory / "upload.json").read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return None
        return directory if meta.get("key") == key else None

    def _require_upload(self, key: str, upload_id: str) -> Path:
        directory = self._upload_dir(key, upload_id)
        if directory is None:
            raise NotFound(f"no multipart upload {upload_id} for {key}")
        return directory

    @staticmethod
    def _stored_parts(directory: Path) -> dict[int, tuple[str, Path]]:
        parts: dict[int, tuple[str, Path]] = {}
        for entry in directory.iterdir():
            if entry.name.startswith("part-"):
                _, number, etag = entry.name.split("-", 2)
                parts[int(number)] = (etag, entry)
        return parts

    def _create_sync(self, key: str, content_type: str | None) -> str:
        upload_id = uuid.uuid4().hex
        directory = self._uploads / upload_id
        directory.mkdir()
        (directory / "upload.json").write_text(
            json.dumps({"key": key, "content_type": content_type}), encoding="utf-8"
        )
        return upload_id

    async def create_multipart(self, key: str, *, content_type: str | None = None) -> str:
        validate_key(key)
        return await self._run(self._create_sync, key, content_type)

    def _part_sync(self, directory: Path, part_number: int, data: bytes) -> PartRef:
        digest = c.md5()
        digest.update(data)
        etag = digest.hexdigest()
        staged = self._new_tmp()
        staged.write_bytes(data)
        previous = self._stored_parts(directory).get(part_number)
        if previous is not None:
            _retry_win(previous[1].unlink)
        final = directory / f"part-{part_number:05d}-{etag}"
        _retry_win(lambda: os.replace(staged, final))
        return PartRef(part_number, etag)

    async def upload_part(self, key: str, upload_id: str, part_number: int, body: bytes) -> PartRef:
        validate_key(key)
        c.check_part_number(part_number)
        directory = self._require_upload(key, upload_id)
        async with self._lock:
            if not directory.exists():
                raise NotFound(f"no multipart upload {upload_id} for {key}")
            return await self._run(self._part_sync, directory, part_number, bytes(body))

    def _assemble_sync(self, parts: Sequence[PartRef], stored: dict[int, tuple[str, Path]]) -> Path:
        staged = self._new_tmp()
        try:
            with staged.open("wb") as out:
                for ref in parts:
                    with stored[ref.part_number][1].open("rb") as part:
                        shutil.copyfileobj(part, out, c.CHUNK_SIZE)
        except BaseException:
            staged.unlink(missing_ok=True)
            raise
        return staged

    async def complete_multipart(
        self, key: str, upload_id: str, parts: Sequence[PartRef]
    ) -> ObjectInfo:
        validate_key(key)
        directory = self._require_upload(key, upload_id)
        async with self._lock:
            try:
                stored = await self._run(self._stored_parts, directory)
                meta = json.loads((directory / "upload.json").read_text(encoding="utf-8"))
            except FileNotFoundError as exc:
                raise NotFound(f"no multipart upload {upload_id} for {key}") from exc
            c.check_parts(parts, {n: etag for n, (etag, _) in stored.items()})
            staged = await self._run(self._assemble_sync, parts, stored)
            etag = c.multipart_etag([p.etag for p in parts])
            info = await self._run(
                self._commit_sync, key, staged, etag, meta.get("content_type"), False
            )
            await self._run(lambda: shutil.rmtree(directory, ignore_errors=True))
            return info

    async def abort_multipart(self, key: str, upload_id: str) -> None:
        validate_key(key)
        directory = self._upload_dir(key, upload_id)
        if directory is not None:
            async with self._lock:
                await self._run(lambda: shutil.rmtree(directory, ignore_errors=True))

    # -- presigning --------------------------------------------------------------------------

    async def presign_get(self, key: str, ttl_s: int) -> str:
        raise NotSupported("FileStore cannot presign URLs")

    async def presign_put(self, key: str, ttl_s: int, *, content_type: str | None = None) -> str:
        raise NotSupported("FileStore cannot presign URLs")
