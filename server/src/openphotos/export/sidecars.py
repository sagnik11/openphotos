"""What an export says about each photo. Pure functions; the format is documented in
server/README.md, "Export".

The JSON sidecar is the complete one and what an import trusts. The XMP sidecar says the date, the
position, the favorite and the tags in terms other programs know. Neither holds anything about where
or how the server stores the file: no object keys, no encryption keys, no tokens.
"""

import json
from collections.abc import Sequence
from datetime import UTC, date, datetime
from typing import Any
from xml.sax.saxutils import escape, quoteattr

from openphotos.db.models import Asset
from openphotos.library.dates import Stamp

VERSION = 1
NAMESPACE = "https://github.com/sagnik11/openphotos/ns/1.0/"
_MINUTE = 10**7  # positions are written in ten-millionths of a minute (about 0.2 mm)


def to_json(value: dict[str, Any]) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def iso(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat() if value is not None else None


def taken_at(asset: Asset) -> dict[str, Any] | None:
    if asset.taken_at_local is None:
        return None
    stamp = Stamp(asset.taken_at_local, asset.tz_offset_min, asset.taken_at_utc)
    return stamp.snapshot(asset.taken_at_source, asset.taken_at_confidence)


def location(asset: Asset) -> dict[str, Any] | None:
    if asset.gps_lat is None or asset.gps_lon is None:
        return None
    return {
        "lat": asset.gps_lat,
        "lon": asset.gps_lon,
        "alt": asset.gps_alt,
        "source": asset.gps_source,
    }


def location_removed(asset: Asset) -> bool:
    """The user took away the position that the file still has."""
    return asset.gps_source == "user" and location(asset) is None


def photo(
    asset: Asset,
    *,
    camera: dict[str, str] | None,
    location_original: dict[str, Any] | None,
    paired_with: dict[str, str] | None,
    albums: list[dict[str, str]],
    tags: Sequence[str] = (),
) -> dict[str, Any]:
    return {
        "format": "openphotos-photo",
        "version": VERSION,
        "id": str(asset.id),
        "sha256": asset.sha256,
        "fileName": asset.file_name,
        "bytes": asset.bytes,
        "mime": asset.mime,
        "kind": asset.kind,
        "isRaw": bool(asset.is_raw),
        "pairedWith": paired_with,
        "favorite": bool(asset.favorite),
        "takenAt": taken_at(asset),
        # What the file itself says, where the user corrected it.
        "takenAtOriginal": asset.taken_at_original if asset.taken_at_source == "user" else None,
        "location": location(asset),
        "locationOriginal": location_original if asset.gps_source == "user" else None,
        "locationRemoved": location_removed(asset),
        "uploadedAt": iso(asset.uploaded_at),
        "width": asset.width,
        "height": asset.height,
        "durationMs": asset.duration_ms,
        "camera": camera,
        "albums": albums,
        "tags": list(tags),
    }


def _degrees(value: float, positive: str, negative: str) -> str:
    """XMP's GPSCoordinate: ``DD,MM.mmmmmmmK``."""
    whole, rest = divmod(round(abs(value) * 60 * _MINUTE), 60 * _MINUTE)
    ref = positive if value >= 0 else negative
    return f"{whole},{rest // _MINUTE:02d}.{rest % _MINUTE:07d}{ref}"


def _offset(minutes: int | None) -> str:
    if minutes is None:
        return ""
    sign = "-" if minutes < 0 else "+"
    return f"{sign}{abs(minutes) // 60:02d}:{abs(minutes) % 60:02d}"


def _subject(tags: Sequence[str]) -> str:
    """The end of the element: with the tags as ``dc:subject``, which programs call keywords."""
    if not tags:
        return "/>\n"
    items = "".join(f"     <rdf:li>{escape(tag)}</rdf:li>\n" for tag in tags)
    return (
        '\n    xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
        f"   <dc:subject>\n    <rdf:Bag>\n{items}    </rdf:Bag>\n   </dc:subject>\n"
        "  </rdf:Description>\n"
    )


def xmp(asset: Asset, tags: Sequence[str] = ()) -> bytes:
    """An XMP packet with the date, position, favorite and tags as they are in OpenPhotos."""
    fields: list[tuple[str, str]] = []
    if asset.taken_at_local is not None:
        local = asset.taken_at_local
        when = local.isoformat(timespec="milliseconds" if local.microsecond else "seconds")
        when += _offset(asset.tz_offset_min)
        fields += [("exif:DateTimeOriginal", when), ("photoshop:DateCreated", when)]
    if asset.gps_lat is not None and asset.gps_lon is not None:
        fields += [
            ("exif:GPSVersionID", "2.3.0.0"),
            ("exif:GPSMapDatum", "WGS-84"),
            ("exif:GPSLatitude", _degrees(asset.gps_lat, "N", "S")),
            ("exif:GPSLongitude", _degrees(asset.gps_lon, "E", "W")),
        ]
        if asset.gps_alt is not None:
            fields += [
                ("exif:GPSAltitude", f"{round(abs(asset.gps_alt) * 1000)}/1000"),
                ("exif:GPSAltitudeRef", "1" if asset.gps_alt < 0 else "0"),
            ]
    if asset.favorite:
        # Five stars is the closest that other programs have.
        fields += [("xmp:Rating", "5"), ("openphotos:Favorite", "True")]
    if location_removed(asset):
        fields.append(("openphotos:LocationRemoved", "True"))
    attributes = "".join(f"\n    {name}={quoteattr(value)}" for name, value in fields)
    return (
        '<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>\n'
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">\n'
        ' <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">\n'
        '  <rdf:Description rdf:about=""\n'
        '    xmlns:xmp="http://ns.adobe.com/xap/1.0/"\n'
        '    xmlns:exif="http://ns.adobe.com/exif/1.0/"\n'
        '    xmlns:photoshop="http://ns.adobe.com/photoshop/1.0/"\n'
        f'    xmlns:openphotos="{NAMESPACE}"{attributes}{_subject(tags)}'
        " </rdf:RDF>\n"
        "</x:xmpmeta>\n"
        '<?xpacket end="w"?>\n'
    ).encode()


_README = """OpenPhotos export
=================

Made on {started}. {which}

photos/   The files exactly as they were uploaded, in a folder per month. Next to
          each one: a .json file with everything OpenPhotos knows about it, and an
          .xmp file with its date, place, favorite and tags for other photo
          programs.
albums/   One file per album: its name, cover, and photos in their order.
openphotos-export.json
          What is in this part, with the SHA-256 of every file.

Dates and places are the ones shown in OpenPhotos, with your corrections. The
photos themselves are not changed: a file can still hold its own, older ones.

This export is not encrypted, and it says when and where your photos were taken.
Keep it somewhere safe.
"""


def readme(*, started: date, part: int, parts: int) -> bytes:
    which = f"Part {part} of {parts}; each can be used without the others." if parts > 1 else ""
    text = _README.format(started=started.isoformat(), which=which)
    return "\r\n".join(line.rstrip() for line in text.splitlines()).encode() + b"\r\n"
