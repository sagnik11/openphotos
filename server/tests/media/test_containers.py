"""What a file is by its first bytes (no database and no tools needed)."""

from pathlib import Path

import pytest

from openphotos.media.containers import container_of
from openphotos.recovery import content

MXF = bytes.fromhex("060e2b34020501010d01020101020400")


@pytest.mark.parametrize(
    ("head", "container", "extension"),
    [
        (b"\x00\x00\x01\xba\x44", "mpeg", "mpg"),
        (MXF, "mxf", "mxf"),
        (b"\x00\x00\x01\x00RED1", "r3d", "r3d"),
        (b"\x00\x00\x01\x00RED2", "r3d", "r3d"),
        (b"\x00\x00\x00\x08wide\x00\x00\x10\x00mdat", "mov", "mov"),
        (b"\x00\x00\x01\xb3", None, "bin"),  # bare MPEG video, without a container
        (MXF[:13], None, "bin"),
        (b"", None, "bin"),
    ],
)
def test_containers(tmp_path: Path, head: bytes, container: str | None, extension: str) -> None:
    data = head + bytes(700) if head else b""
    assert container_of(data) == container
    path = tmp_path / "file"
    path.write_bytes(data)
    assert content.extension(path) == extension  # what a file no backup knows is named
