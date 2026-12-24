"""Loaded models: made on first use, shared, and dropped when nobody used them for a while.

A model takes some hundred megabytes of memory and a second to load. ``Sessions.use`` hands out one
loaded copy to everybody who asks for the same file; ``idle_seconds`` after the last of them it is
gone again. ``run`` computes in a thread, so the event loop goes on.

Few threads, and they do not spin while they wait: the api and the other jobs share the cores.
"""

import asyncio
import contextlib
import os
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, TypeVar

from openphotos.ml import files
from openphotos.ml.manifest import ModelFile
from openphotos.storage.protocol import ObjectStore

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray

    Array = NDArray[np.generic]

T = TypeVar("T")

IDLE_SECONDS = 300.0
MAX_THREADS = 4

Obtain = Callable[[ModelFile], Awaitable[bytes]]


def threads() -> int:
    return max(1, min(MAX_THREADS, os.cpu_count() or 1))


class Session:
    """One ONNX model in memory."""

    def __init__(self, inner: Any) -> None:
        #: The ``onnxruntime.InferenceSession`` itself, for code that runs in a thread of its own.
        self.raw = inner
        self.inputs: list[str] = [i.name for i in inner.get_inputs()]
        self.outputs: list[str] = [o.name for o in inner.get_outputs()]

    async def run(
        self, inputs: "Mapping[str, Array]", outputs: list[str] | None = None
    ) -> "list[Array]":
        return await asyncio.to_thread(self.raw.run, outputs, dict(inputs))


def _open_onnx(data: bytes) -> Session:
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = threads()
    options.inter_op_num_threads = 1
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    options.log_severity_level = 3
    return Session(ort.InferenceSession(data, options, providers=["CPUExecutionProvider"]))


def _open_tokenizer(data: bytes) -> Any:
    from tokenizers import Tokenizer

    return Tokenizer.from_str(data.decode("utf-8"))


@dataclass
class _Entry:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    value: Any = None
    users: int = 0
    timer: asyncio.TimerHandle | None = None


class Sessions:
    def __init__(self, idle_seconds: float = IDLE_SECONDS) -> None:
        self._idle = idle_seconds
        self._entries: dict[str, _Entry] = {}

    @contextlib.asynccontextmanager
    async def use(
        self, file: ModelFile, obtain: Obtain, open_: Callable[[bytes], T]
    ) -> AsyncIterator[T]:
        """The opened file. ``obtain`` gets its bytes if it is not in memory."""
        entry = self._entries.setdefault(file.sha256, _Entry())
        entry.users += 1
        if entry.timer is not None:
            entry.timer.cancel()
            entry.timer = None
        try:
            async with entry.lock:
                if entry.value is None:
                    entry.value = await asyncio.to_thread(open_, await obtain(file))
            yield entry.value
        finally:
            entry.users -= 1
            if not entry.users:
                if entry.value is None:
                    self._entries.pop(file.sha256, None)
                else:
                    entry.timer = asyncio.get_running_loop().call_later(
                        self._idle, self._drop, file.sha256, entry
                    )

    def _drop(self, name: str, entry: _Entry) -> None:
        if not entry.users and self._entries.get(name) is entry:
            del self._entries[name]

    @property
    def loaded(self) -> int:
        return sum(e.value is not None for e in self._entries.values())

    def onnx(
        self, file: ModelFile, obtain: Obtain
    ) -> contextlib.AbstractAsyncContextManager[Session]:
        return self.use(file, obtain, _open_onnx)

    def tokenizer(
        self, file: ModelFile, obtain: Obtain
    ) -> contextlib.AbstractAsyncContextManager[Any]:
        """A ``tokenizers.Tokenizer``."""
        return self.use(file, obtain, _open_tokenizer)


SESSIONS = Sessions()  # one per process


def from_bucket(store: ObjectStore) -> Obtain:
    """For the api: never asks the source."""

    async def obtain(file: ModelFile) -> bytes:
        return await files.load(store, file)

    return obtain
