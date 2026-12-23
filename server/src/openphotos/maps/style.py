"""The MapLibre style and glyph files, every URL pointing back at this server.

The style is built for the Protomaps basemap schema (layers ``earth``, ``landcover``, ``landuse``,
``water``, ``roads``, ``boundaries``, ``places``). It is small on purpose: land, water, borders and
place names. Photo markers, clusters and the heatmap are drawn by the client on top (OP-045).

Two sources: ``world`` (the bundled archive) is always there. ``extract`` (the owner's chosen
bucket archive, if any) is drawn over it with the same layers, so outside the extract's area the
map falls back to the world basemap and inside it gains detail.

No sprite is referenced: nothing in the style is an icon. Glyphs are Noto Sans (SIL OFL 1.1) from
``server/assets/maps/fonts``: the Latin, Greek and Cyrillic blocks plus Latin Extended Additional
and General Punctuation, in Regular and Medium. A name in another script draws without those
characters; labels use the English name (``name:en``) when the tile has one, which Protomaps tiles
do for places, so the default map is readable. ``lang`` picks another ``name:<lang>``.

URLs in the style are absolute and use the origin the request came in on, because MapLibre
resolves tile and glyph requests in worker threads where a relative URL has no base.
"""

import html
import json
import re
from pathlib import Path
from typing import Any

from openphotos.maps.bundled import FONTS_DIR, Bundled

FONT_REGULAR = "Noto Sans Regular"
FONT_MEDIUM = "Noto Sans Medium"
FONTS = (FONT_REGULAR, FONT_MEDIUM)

_LANG = re.compile(r"^[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})?$")
_RANGE = re.compile(r"^([0-9]{1,5})-([0-9]{1,5})$")

# Colours: a quiet theme close to the app's neutral surfaces, light and dark.
LIGHT = {
    "land": "#f2efe9",
    "water": "#c9dbe8",
    "green": "#dfe8d3",
    "glacier": "#fbfcfd",
    "barren": "#ece7dc",
    "urban": "#eae6df",
    "country": "#a79f96",
    "region": "#c5beb5",
    "road": "#dcd3c8",
    "text": "#4b4a50",
    "region_text": "#77757c",
    "halo": "#ffffff",
}
DARK = {
    "land": "#232833",
    "water": "#121a28",
    "green": "#222f2b",
    "glacier": "#353c4a",
    "barren": "#282c34",
    "urban": "#2a2f3b",
    "country": "#6d7383",
    "region": "#484e5d",
    "road": "#3a4050",
    "text": "#d6d4cc",
    "region_text": "#a4a8b5",
    "halo": "#161a23",
}
THEMES = {"light": LIGHT, "dark": DARK}


def valid_lang(lang: str) -> bool:
    return _LANG.fullmatch(lang) is not None


def _name(lang: str) -> list[Any]:
    fields: list[Any] = [["get", f"name:{lang}"], ["get", "name"]]
    return ["coalesce", *fields]


def _layers(
    src: str, pfx: str, lang: str, colors: dict[str, str], *, base: bool
) -> list[dict[str, Any]]:
    def layer(id_: str, type_: str, source_layer: str, **rest: Any) -> dict[str, Any]:
        return {
            "id": f"{pfx}{id_}",
            "type": type_,
            "source": src,
            "source-layer": source_layer,
            **rest,
        }

    kind = ["get", "kind"]
    layers: list[dict[str, Any]] = []
    if base:
        layers.append(
            {
                "id": "background",
                "type": "background",
                "paint": {"background-color": colors["water"]},
            }
        )
    layers += [
        layer("earth", "fill", "earth", paint={"fill-color": colors["land"]}),
        layer(
            "landcover",
            "fill",
            "landcover",
            paint={
                "fill-color": [
                    "match",
                    kind,
                    ["forest", "grassland", "scrub"],
                    colors["green"],
                    "glacier",
                    colors["glacier"],
                    "barren",
                    colors["barren"],
                    "urban_area",
                    colors["urban"],
                    colors["land"],
                ],
                "fill-opacity": 0.85,
            },
        ),
        layer(
            "landuse",
            "fill",
            "landuse",
            minzoom=3,
            filter=[
                "in",
                kind,
                ["literal", ["park", "national_park", "nature_reserve", "wood", "forest"]],
            ],
            paint={"fill-color": colors["green"], "fill-opacity": 0.7},
        ),
        layer("water", "fill", "water", paint={"fill-color": colors["water"]}),
        layer(
            "roads",
            "line",
            "roads",
            minzoom=4,
            paint={
                "line-color": colors["road"],
                "line-width": ["interpolate", ["linear"], ["zoom"], 4, 0.4, 10, 1.4, 16, 3],
            },
        ),
        layer(
            "boundary-region",
            "line",
            "boundaries",
            minzoom=3,
            filter=["in", kind, ["literal", ["region", "macroregion"]]],
            paint={
                "line-color": colors["region"],
                "line-width": 0.7,
                "line-dasharray": [3, 2],
            },
        ),
        layer(
            "boundary-country",
            "line",
            "boundaries",
            filter=["in", kind, ["literal", ["country", "unrecognized_country"]]],
            paint={
                "line-color": colors["country"],
                "line-width": ["interpolate", ["linear"], ["zoom"], 0, 0.5, 6, 1.2, 12, 2],
            },
        ),
    ]
    text_paint = {
        "text-color": colors["text"],
        "text-halo-color": colors["halo"],
        "text-halo-width": 1.4,
    }
    layers += [
        layer(
            "places-locality",
            "symbol",
            "places",
            minzoom=4,
            filter=[
                "all",
                ["==", kind, "locality"],
                ["<=", ["coalesce", ["get", "min_zoom"], 0], ["zoom"]],
            ],
            layout={
                "text-field": _name(lang),
                "text-font": [FONT_REGULAR],
                "text-size": ["interpolate", ["linear"], ["zoom"], 4, 10, 10, 13, 14, 16],
                "text-max-width": 8,
                "symbol-sort-key": ["coalesce", ["get", "sort_key"], 0],
            },
            paint=text_paint,
        ),
        layer(
            "places-region",
            "symbol",
            "places",
            minzoom=3,
            filter=["==", kind, "region"],
            layout={
                "text-field": _name(lang),
                "text-font": [FONT_REGULAR],
                "text-size": ["interpolate", ["linear"], ["zoom"], 3, 9, 8, 13],
                "text-transform": "uppercase",
                "text-letter-spacing": 0.08,
                "text-max-width": 8,
            },
            paint={**text_paint, "text-color": colors["region_text"]},
        ),
        layer(
            "places-country",
            "symbol",
            "places",
            filter=["==", kind, "country"],
            layout={
                "text-field": _name(lang),
                "text-font": [FONT_MEDIUM],
                "text-size": ["interpolate", ["linear"], ["zoom"], 1, 10, 4, 14, 8, 18],
                "text-max-width": 7,
                "symbol-sort-key": ["coalesce", ["get", "sort_key"], 0],
            },
            paint=text_paint,
        ),
    ]
    return layers


def _attribution_html(text: str, url: str | None) -> str:
    safe = html.escape(text)
    if url and url.startswith("https://"):
        return f'<a href="{html.escape(url)}" target="_blank" rel="noopener">{safe}</a>'
    return safe


def build_style(
    origin: str,
    world: Bundled,
    extract: tuple[str, str] | None = None,
    *,
    lang: str = "en",
    theme: str = "light",
) -> dict[str, Any]:
    """The style document. ``origin`` is ``scheme://host[:port]`` of this server as the client sees
    it. ``extract`` is ``(archive name, plain-text attribution)`` of the active bucket archive."""
    if not valid_lang(lang):
        raise ValueError("invalid language code")
    origin = origin.rstrip("/")
    sources: dict[str, Any] = {
        "world": {
            "type": "vector",
            "url": f"pmtiles://{origin}/api/maps/{world.name}.pmtiles",
            "attribution": _attribution_html(world.attribution, world.attribution_url),
        }
    }
    colors = THEMES[theme]
    layers = _layers("world", "", lang, colors, base=True)
    if extract is not None:
        name, attribution = extract
        sources["extract"] = {
            "type": "vector",
            "url": f"pmtiles://{origin}/api/maps/{name}.pmtiles",
            "attribution": ""
            if attribution == world.attribution
            else _attribution_html(attribution, None),
        }
        layers += _layers("extract", "x-", lang, colors, base=False)
    return {
        "version": 8,
        "name": "OpenPhotos",
        "glyphs": f"{origin}/api/maps/fonts/{{fontstack}}/{{range}}.pbf",
        "sources": sources,
        "layers": layers,
        "metadata": {"openphotos:lang": lang},
    }


def style_bytes(style: dict[str, Any]) -> bytes:
    return json.dumps(style, separators=(",", ":"), sort_keys=False).encode()


# --- Glyphs -----------------------------------------------------------------------------------


def glyph_file(maps_dir: Path, fontstack: str, glyph_range: str) -> tuple[bool, Path | None]:
    """``(known, path)`` for ``fonts/<fontstack>/<range>.pbf``.

    ``known`` is False for a font stack or range that cannot exist (404). For a valid range the
    server does not ship (other scripts), ``path`` is ``None``: the caller answers with an empty
    glyph set, which MapLibre accepts, instead of an error that it would log for every tile.
    """
    if fontstack not in FONTS:
        return False, None
    m = _RANGE.fullmatch(glyph_range)
    if m is None:
        return False, None
    start, end = int(m.group(1)), int(m.group(2))
    if start % 256 != 0 or end != start + 255 or start > 65280:
        return False, None
    path = maps_dir / FONTS_DIR / fontstack / f"{start}-{end}.pbf"
    return True, path if path.is_file() else None
