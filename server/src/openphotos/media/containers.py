"""What kind of file the first bytes say this is, for the containers of videos."""

# The start of an MXF header partition (SMPTE ST 377-1), as cameras write it: at byte 0.
_MXF = bytes.fromhex("060e2b34020501010d0102010102")
_BOXES = (b"ftyp", b"moov", b"mdat", b"free", b"wide", b"skip")


def container_of(head: bytes) -> str | None:
    """``mov`` (MP4, MOV, 3GP and the camera RAW formats built like them), ``matroska``, ``avi``,
    ``mpegts``, ``mpeg`` (program stream), ``mxf`` or ``r3d``; ``None`` for anything else. The
    names are ffmpeg's demuxers. ``head``: 600 bytes or more, or the whole file."""
    if len(head) >= 12 and head[4:8] in _BOXES:
        return "mov"
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return "matroska"
    if head[:4] == b"RIFF" and head[8:12] == b"AVI ":
        return "avi"
    for offset, packet in ((0, 188), (4, 192)):  # TS, and M2TS/MTS with a 4-byte timestamp
        marks = [offset + i * packet for i in range(3)]
        if len(head) > marks[-1] and all(head[m] == 0x47 for m in marks):
            return "mpegts"
    if head[:4] == b"\x00\x00\x01\xba":
        return "mpeg"
    if head.startswith(_MXF):
        return "mxf"
    if head[4:8] in (b"RED1", b"RED2"):
        return "r3d"
    return None
