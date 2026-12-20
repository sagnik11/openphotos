"""Streaming encryption and decryption keep memory bounded by a few chunks (OP-018)."""

import tracemalloc
from collections.abc import AsyncIterator

import pytest
from cryptokit import C64, expect, lk, obj_id

from openphotos.crypto import ObjectEncryptor, Role, decrypt_stream
from openphotos.crypto.ophe import OpenedObject

TOTAL = 64 * 1024 * 1024  # 64 MiB, 1024 chunks
PIECE = 100_003  # deliberately not aligned with the chunk size
BOUND = 8 * C64 + 2 * PIECE  # "a few chunks" plus the input piece being consumed (~0.7 MB)


async def source(piece: bytes, total: int) -> AsyncIterator[bytes]:
    sent = 0
    while sent < total:
        n = min(len(piece), total - sent)
        yield piece if n == len(piece) else piece[:n]
        sent += n


async def measure(stream: AsyncIterator[bytes]) -> tuple[int, int]:
    """Consume ``stream`` and return (bytes seen, peak traced memory during consumption)."""
    seen = 0
    tracemalloc.start()
    try:
        tracemalloc.reset_peak()
        async for chunk in stream:
            seen += len(chunk)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return seen, peak


@pytest.mark.anyio
async def test_encrypt_stream_memory_is_bounded() -> None:
    piece = bytes(PIECE)
    enc = ObjectEncryptor(lk(), role=Role.VIDEO720, object_id=obj_id(20))
    seen, peak = await measure(enc.stream(source(piece, TOTAL)))
    assert enc.plaintext_bytes == TOTAL
    assert seen == 108 + TOTAL + 16 * (TOTAL // C64)
    assert peak < BOUND, f"peak {peak} bytes"


@pytest.mark.anyio
async def test_encrypt_then_decrypt_pipeline_memory_is_bounded() -> None:
    piece = bytes(PIECE)
    enc = ObjectEncryptor(lk(), role=Role.VIDEO720, object_id=obj_id(20))
    opened = OpenedObject(enc.header_bytes, lk(), expect(20, Role.VIDEO720))
    pipeline = opened.decrypt_stream(enc.stream(source(piece, TOTAL)), plaintext_len=TOTAL)
    seen, peak = await measure(pipeline)
    assert seen == TOTAL
    assert peak < BOUND, f"peak {peak} bytes"


@pytest.mark.anyio
async def test_decrypt_without_length_memory_is_bounded() -> None:
    piece = bytes(PIECE)
    enc = ObjectEncryptor(lk(), role=Role.VIDEO720, object_id=obj_id(20))
    pipeline = decrypt_stream(enc.stream(source(piece, TOTAL)), lk(), expect(20, Role.VIDEO720))
    seen, peak = await measure(pipeline)
    assert seen == TOTAL
    assert peak < BOUND, f"peak {peak} bytes"
