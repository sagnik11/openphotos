"""XMP and IPTC readers.

XMP is not parsed with an XML parser: the packet comes from an untrusted file and XML entity
expansion is a known denial of service. The few properties we use are plain attributes or simple
elements of ``rdf:Description`` and are pulled out with bounded regular expressions on a
size-capped packet. Packets with a DOCTYPE or ENTITY are refused outright.
"""

import re
from datetime import datetime
from typing import Any

from openphotos.media.dates import Stamp, parse_exif_datetime, parse_iso_datetime, parse_offset

MAX_XMP = 256 * 1024
XMP_NAMESPACE = b"http://ns.adobe.com/xap/1.0/\x00"
EXIF_HEADER = b"Exif\x00\x00"

_XMP_PROPS = (
    "xmp:CreateDate",
    "xmp:ModifyDate",
    "xmp:CreatorTool",
    "photoshop:DateCreated",
    "exif:DateTimeOriginal",
    "exif:DateTimeDigitized",
    "tiff:Make",
    "tiff:Model",
    "tiff:Orientation",
    "aux:LensModel",
    "xmp:Rating",
)


def _prop_patterns(name: str) -> tuple[re.Pattern[bytes], re.Pattern[bytes]]:
    esc = re.escape(name.encode())
    return (
        re.compile(esc + rb'\s*=\s*"([^"]{1,200})"'),  # attribute form
        re.compile(rb"<" + esc + rb"[^>]{0,200}>([^<]{1,200})</" + esc + rb">"),  # element form
    )


_PATTERNS = {name: _prop_patterns(name) for name in _XMP_PROPS}


def parse_xmp(packet: bytes) -> dict[str, str]:
    """Simple string properties of interest from an XMP packet; ``{}`` when refused."""
    packet = packet[:MAX_XMP]
    head = packet.lower()
    if b"<!doctype" in head or b"<!entity" in head:
        return {}
    found: dict[str, str] = {}
    for name, patterns in _PATTERNS.items():
        for pattern in patterns:
            m = pattern.search(packet)
            if m:
                found[name] = m.group(1).decode("utf-8", "replace").strip()
                break
    return found


def xmp_stamp(props: dict[str, str]) -> Stamp | None:
    """The best capture-ish stamp in the XMP: CreateDate, DateCreated, then exif:*."""
    for key in (
        "exif:DateTimeOriginal",
        "xmp:CreateDate",
        "photoshop:DateCreated",
        "exif:DateTimeDigitized",
    ):
        value = props.get(key)
        if not value:
            continue
        stamp = parse_iso_datetime(value) or parse_exif_datetime(value)
        if stamp:
            return stamp
    return None


# --- IPTC (Photoshop image resource 0x0404 inside APP13) -----------------------------------------

_IPTC_NAMES = {
    (2, 5): "ObjectName",
    (2, 25): "Keywords",
    (2, 55): "DateCreated",
    (2, 60): "TimeCreated",
    (2, 80): "By-line",
    (2, 90): "City",
    (2, 101): "Country",
    (2, 105): "Headline",
    (2, 120): "Caption",
}
MAX_IPTC_RECORDS = 512


def parse_iptc_block(data: bytes) -> dict[str, Any]:
    """The IPTC-IIM records of a Photoshop APP13 payload (``Photoshop 3.0\\0`` + 8BIM blocks)."""
    out: dict[str, Any] = {}
    if not data.startswith(b"Photoshop 3.0\x00"):
        return out
    pos, end = 14, len(data)
    blocks = 0
    while pos + 12 <= end and blocks < 64:
        blocks += 1
        if data[pos : pos + 4] != b"8BIM":
            break
        res_id = int.from_bytes(data[pos + 4 : pos + 6], "big")
        name_len = data[pos + 6]
        pascal = 1 + name_len  # the pascal name, length byte included, is padded to even length
        pos += 6 + pascal + pascal % 2
        if pos + 4 > end:
            break
        size = int.from_bytes(data[pos : pos + 4], "big")
        pos += 4
        body = data[pos : pos + size]
        if res_id == 0x0404:
            _parse_iim(body, out)
        pos += size + (size % 2)
    return out


def _parse_iim(body: bytes, out: dict[str, Any]) -> None:
    pos, records = 0, 0
    while pos + 5 <= len(body) and records < MAX_IPTC_RECORDS:
        records += 1
        if body[pos] != 0x1C:
            break
        record, dataset = body[pos + 1], body[pos + 2]
        length = int.from_bytes(body[pos + 3 : pos + 5], "big")
        pos += 5
        if length & 0x8000:  # extended-length dataset: not used by the fields we read
            break
        value = body[pos : pos + length]
        pos += length
        name = _IPTC_NAMES.get((record, dataset))
        if name is None:
            continue
        text = value.decode("utf-8", "replace").strip("\x00 ")[:2000]
        if name == "Keywords":
            keywords = out.setdefault(name, [])
            if len(keywords) < 64:
                keywords.append(text)
        else:
            out.setdefault(name, text)


def iptc_stamp(iptc: dict[str, Any]) -> Stamp | None:
    """DateCreated (``YYYYMMDD``) with TimeCreated (``HHMMSS`` plus optional ``+HHMM``)."""
    day = iptc.get("DateCreated")
    time_text = iptc.get("TimeCreated")
    if not isinstance(day, str) or not isinstance(time_text, str):
        return None
    m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})", day)
    t = re.fullmatch(r"(\d{2})(\d{2})(\d{2})(?:([+-]\d{2}):?(\d{2}))?", time_text)
    if not m or not t:
        return None
    try:
        local = datetime(int(m[1]), int(m[2]), int(m[3]), int(t[1]), int(t[2]), int(t[3]))
    except ValueError:
        return None
    offset = parse_offset(f"{t[4]}{t[5]}") if t[4] else None
    return Stamp(local, offset)
