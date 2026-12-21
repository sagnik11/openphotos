"""A reference decoder for the timeline index (server/README.md, "Timeline index"), written
from the documentation rather than from the encoder, so the tests check the documented format."""

import struct
import uuid
from dataclasses import dataclass


@dataclass
class Decoded:
    version: int
    count: int
    sync_token: int
    ids: list[uuid.UUID]
    keys_us: list[int]
    aspects: list[int]
    colors: list[int]
    flags: list[int]
    videos: dict[int, int]  # position -> duration in ms


def decode(data: bytes) -> Decoded:
    magic, version, header_flags, n, m, token = struct.unpack_from("<4sHHIId", data, 0)
    assert magic == b"OPTL"
    assert header_flags == 0
    assert data[24:32] == bytes(8)
    at = 32
    ids = [uuid.UUID(bytes=data[at + 16 * i : at + 16 * i + 16]) for i in range(n)]
    at += 16 * n
    keys = struct.unpack_from(f"<{n}d", data, at)
    at += 8 * n
    aspects = struct.unpack_from(f"<{n}H", data, at)
    at += 2 * n
    colors = struct.unpack_from(f"<{n}H", data, at)
    at += 2 * n
    flags = list(data[at : at + n])
    at += n
    at += -at % 4
    positions = struct.unpack_from(f"<{m}I", data, at)
    at += 4 * m
    durations = struct.unpack_from(f"<{m}I", data, at)
    at += 4 * m
    assert at == len(data), "trailing bytes"
    return Decoded(
        version=version,
        count=n,
        sync_token=int(token),
        ids=ids,
        keys_us=[int(k) for k in keys],
        aspects=list(aspects),
        colors=list(colors),
        flags=flags,
        videos=dict(zip(positions, durations, strict=True)),
    )
