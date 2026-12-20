"""FileStore: the conformance suite plus behaviour specific to the filesystem adapter."""

import json
from pathlib import Path

import anyio
import pytest
from conformance import ObjectStoreConformance, payload, read, stream_of

from openphotos.storage import FileStore, InvalidKey, NotFound


class TestFileStoreConformance(ObjectStoreConformance):
    @pytest.fixture
    def store(self, tmp_path: Path) -> FileStore:
        return FileStore(tmp_path / "store")


@pytest.mark.anyio
class TestFileStoreSpecifics:
    @pytest.fixture
    def root(self, tmp_path: Path) -> Path:
        return tmp_path / "store"

    @pytest.fixture
    def store(self, root: Path) -> FileStore:
        return FileStore(root)

    def staged_files(self, root: Path) -> list[Path]:
        return [p for p in (root / "tmp").iterdir()]

    async def test_no_staging_files_left_after_success_or_failure(
        self, store: FileStore, root: Path
    ) -> None:
        async def broken():  # noqa: ANN202
            yield b"partial"
            raise RuntimeError("boom")

        await store.put("a", b"ok")
        await store.put("a", stream_of(b"new"))
        with pytest.raises(RuntimeError):
            await store.put("a", broken())
        await store.copy("a", "b")
        await store.delete(["a", "b"])
        assert self.staged_files(root) == []

    async def test_state_survives_reopening(self, root: Path) -> None:
        first = FileStore(root)
        await first.put("o/ab/x", b"persisted", content_type="image/png")
        second = FileStore(root)
        info = await second.head("o/ab/x")
        assert info is not None
        assert (info.size, info.content_type) == (9, "image/png")
        assert await read(second, "o/ab/x") == b"persisted"

    async def test_object_bytes_are_stored_as_is(self, store: FileStore, root: Path) -> None:
        await store.put("o/ab/x", b"raw bytes")
        assert (root / "objects" / "d_o" / "d_ab" / "f_x").read_bytes() == b"raw bytes"

    async def test_missing_sidecar_falls_back_to_stat(self, store: FileStore, root: Path) -> None:
        await store.put("k", b"12345", content_type="text/plain")
        (root / "meta" / "f_k.json").unlink()
        info = await store.head("k")
        assert info is not None
        assert info.size == 5
        assert info.etag
        assert info.content_type is None

    async def test_stale_sidecar_is_ignored(self, store: FileStore, root: Path) -> None:
        await store.put("k", b"12345", content_type="text/plain")
        sidecar = root / "meta" / "f_k.json"
        meta = json.loads(sidecar.read_text())
        meta["size"] = 999  # as if the data file had been replaced without updating the sidecar
        sidecar.write_text(json.dumps(meta))
        info = await store.head("k")
        assert info is not None
        assert info.content_type is None

    async def test_replace_while_reading_does_not_fail(self, store: FileStore) -> None:
        # Windows refuses to replace a file that has an open handle; reads must not hold one.
        await store.put("k", payload(3_000_000, 1))
        stream = await store.get("k")
        first = await anext(stream)
        await store.put("k", b"replacement")
        await store.delete(["k"])
        assert first
        with pytest.raises(NotFound):
            async for _ in stream:
                pass

    async def test_concurrent_reads_and_writes(self, store: FileStore) -> None:
        versions = [payload(400_000, i) for i in range(4)]
        await store.put("k", versions[0])
        failures: list[BaseException] = []

        async def writer() -> None:
            for version in versions * 3:
                await store.put("k", version)

        async def reader() -> None:
            try:
                for _ in range(10):
                    await store.head("k")
                    await read(store, "k")
            except NotFound as exc:  # pragma: no cover
                failures.append(exc)

        async with anyio.create_task_group() as tg:
            tg.start_soon(writer)
            tg.start_soon(reader)
            tg.start_soon(reader)
        assert failures == []

    async def test_traversal_never_reaches_the_filesystem(
        self, store: FileStore, tmp_path: Path
    ) -> None:
        with pytest.raises(InvalidKey):
            await store.put("../outside", b"x")
        assert not (tmp_path / "outside").exists()
        assert not (tmp_path / "f_outside").exists()

    async def test_multipart_staging_is_cleaned_up(self, store: FileStore, root: Path) -> None:
        upload_id = await store.create_multipart("k")
        ref = await store.upload_part("k", upload_id, 1, b"x")
        assert (root / "uploads" / upload_id).is_dir()
        await store.complete_multipart("k", upload_id, [ref])
        assert list((root / "uploads").iterdir()) == []
        other = await store.create_multipart("j")
        await store.abort_multipart("j", other)
        assert list((root / "uploads").iterdir()) == []
