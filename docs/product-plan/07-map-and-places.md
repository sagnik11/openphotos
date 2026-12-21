# 07. Map and places

Back to [index](./README.md). Previous: [06 Faces and people](./06-faces-and-people.md). Next: [08 Roadmap](./08-roadmap.md).

This is the spec for the owner's request to "show all the images like a map". It covers the map view, place pages, adding locations to photos that lack GPS, tiles, reverse geocoding, attribution, performance and location privacy. Per [11 Q14](./11-decisions.md), tiles are PMTiles archives served by the user's own server, with no third-party tile requests. Built in Phase 4 ([08](./08-roadmap.md)); it depends on GPS extraction and place assignment from the upload pipeline in Phase 2 and on the filter bar from Phase 3.

## 1. What the user gets

1. **Map** (`/map`): every geotagged photo and video in the current filter, as clustered markers or a heatmap, with a time filter.
2. **Places** (`/places`, `/places/:id`): a list and a page per city, region and country, with human-readable names.
3. **Place as a facet** everywhere: day headers, the filter bar, search ("in Goa"), and as nodes in the graph view ([12](./12-graph-view.md)). Specified in [04](./04-browse-sort-filter.md).
4. **Set location** for photos with no GPS.
5. **Location privacy**: control over whether coordinates are included when sharing or exporting.

## 2. Map view

### 2.1 Layout

```
┌──────────────┬───────────────────────────────────────────────────────────────┐
│ sidebar      │ [ Search…                           ] [Filters (2)] [+ Upload] │
│              ├───────────────────────────────────────────────────────────────┤
│              │ (Year: 2024 ✕) (People: Priya ✕)          1,902 on map · 311   │
│              │ [Timeline|List|Bento|Map|Graph]            without location ▸  │
│              ├───────────────────────────────────────────────────────────────┤
│              │                                        [Clusters | Heatmap]   │
│              │            (412)                                    [+] [−]   │
│              │                         (38)                        [◎ Fit]   │
│              │      (1,104)                                                  │
│              │                    ▣ ← single photo thumbnail marker          │
│              │                                                               │
│              │  © OpenStreetMap contributors · Protomaps                     │
│              ├───────────────────────────────────────────────────────────────┤
│              │ 2015 ▁▂▁▃▇▅▂▁▁▂▃█▆▂▁ 2026     [◀ Jun 2024 ━━━━ Aug 2024 ▶]    │
│              ├───────────────────────────────────────────────────────────────┤
│              │ Palolem, Goa · 412 photos · 12–19 Dec 2024      Open place ▸  │
│              │ ▢ ▢ ▢ ▢ ▢ ▢ ▢ ▢ ▢ ▢ ▢ ▢  →                                    │
└──────────────┴───────────────────────────────────────────────────────────────┘
```

- The map uses the same filter state as the other views. Switching between Timeline and Map keeps chips and query string. `/map?y=2024&person=…` is valid.
- Map position is in the URL as `ll=lat,lon&z=zoom` (rounded to 4 decimals), updated with `replaceState`.
- "Fit" zooms to the bounds of the filtered set. That is also the initial view.
- The bottom strip shows the items of the selected cluster or of the current viewport, in timeline order, virtualized. Clicking one opens the modal viewer ([04 section 3.5](./04-browse-sort-filter.md#35-modal-viewer)) with the strip's list as its previous/next order.
- On small screens the strip is a draggable bottom sheet with three heights, plus buttons to step between heights (non-drag alternative).

### 2.2 Clustered markers

| Aspect | Spec |
|---|---|
| Data | `POST /api/map/points` takes the filter and returns the geotagged items as a compact binary payload: latitude and longitude as Float32 plus an ordinal into the timeline index, 12 bytes per point, compressed in transit. 100k points is 1.2 MB before compression. Cached with the same ETag scheme as the timeline index. |
| Engine | `supercluster` (ISC) in the browser's layout worker, radius 60 px, max cluster zoom 16. Clustering on the client keeps panning and zooming free of network round trips. |
| Cluster marker | Circle with count; three size steps (< 10, < 100, ≥ 100). Color from the design tokens, with count text meeting 4.5:1 contrast. Rendered as a MapLibre circle + symbol layer from a GeoJSON source updated per viewport change. |
| Single photo | At zoom where a point is unclustered: a 48 px rounded thumbnail marker, loaded from the thumbnail endpoint. At most 150 thumbnail markers on screen; beyond that, points stay as dots. |
| Click cluster | If its points span more than about 100 m: zoom to the cluster's expansion zoom. Otherwise: select it and show its items in the strip. `Shift`+click always selects without zooming. |
| Same-coordinate stacks | A cluster that cannot expand shows as a stack icon with count; click opens the strip. |
| Hover / focus | Tooltip: "412 photos · Palolem, Goa · Dec 2024". |
| Selection | Lasso (drag with `Alt`) or "Select all in view" adds the items to the normal selection so the selection bar works (add to album, set location, export). |

### 2.3 Heatmap

- A MapLibre `heatmap` layer over the same points, weight 1 per item, radius and intensity interpolated by zoom. Above zoom 13 it fades into individual dots.
- Toggle "Clusters | Heatmap" is a two-option segmented control; the choice is stored in the URL (`layer=heat`).
- Heatmap colors use a single-hue ramp built from the existing palette that stays readable for color-blind users and does not rely on red/green.
- Priority P1 ([02 MAP-6](./02-product-requirements.md#55-map-and-places)).

### 2.4 Time filter on the map

- A histogram strip under the map shows counts per month for the filtered, geotagged set, with a two-handle range slider.
- Dragging the handles narrows the points already in the client, so the map updates live, at most once per frame. On release the range is written to `from`/`to` (the same parameters as the Date facet) and the facet counts refresh from the server.
- A "Play" button steps the window month by month to animate a trip or a year. It is off under reduced motion and can always be stepped manually with ◀ ▶.
- Keyboard: each handle is a `slider`; ←/→ move one month, PageUp/PageDown one year.
- "Follow viewport" option (off by default): the histogram counts only items inside the current map bounds, which answers "when was I here?".

### 2.5 Accessibility

- A map is not usable by everyone, so everything on it is reachable another way: the Places list, the Place facet, and the strip, which is a normal grid.
- The map container is one tab stop with `role="application"` and a label. Arrow keys pan, `+`/`-` zoom, `Tab` moves to the cluster list for the current viewport (a visually hidden but focusable list of clusters, largest first), `Enter` on a list item selects that cluster.
- Result and selection changes are announced: "412 photos in Palolem, Goa".
- Controls are at least 44 px on touch.

## 3. Places

### 3.1 Data

Each geotagged asset gets a `placeId` during upload processing: the nearest populated place from the gazetteer on the server (section 5). A place has a name, a first-level administrative region, and a country, which gives a three-level hierarchy: Country › Region › City.

### 3.2 Places list (`/places`)

- Grouped by country, then region, each row showing cover photo, name, photo count and date range. Sort by count (default), name, or most recent visit.
- A "Trips" suggestion (P1): runs of consecutive days spent more than 50 km from the user's most common place, labelled "Goa, 12–19 Dec 2024". Trips are saved filters (`place` + `from`/`to`) that the user can turn into albums. They build on the events computed for the graph view ([12](./12-graph-view.md#22-events)).
- First row: "No location (311)" linking to the set-location flow.

### 3.3 Place page (`/places/:id`)

| Part | Contents |
|---|---|
| Header | Name with region and country, photo count, first and last date, "Show on map", "Show in graph" |
| Mini map | Non-interactive by default (click to open `/map` at these bounds). 240 px high. Shows this place's points. |
| Visits | Chips per visit (gap of more than 7 days starts a new visit): "Dec 2024 (412)", "Mar 2019 (38)". Clicking one sets the date range. |
| Body | The standard views filtered by `place=<id>` |
| Nearby | Up to 6 other places within 50 km that have photos |
| Attribution | "Place names from GeoNames" (section 7) |

Region and country pages are the same page with a larger set and a list of contained places.

### 3.4 Naming rules

- Display the gazetteer name in the user's locale when an alternate name exists in the bundled data, else the default name.
- The user can rename a place for themselves ("Home", "Grandma's house") from the place page. A custom name is stored in the user's library and never exported unless "Include custom place names" is ticked.
- A user can define a personal place: a point and radius with a name. Photos inside it use that name in headers. Personal places are never included in shares.

## 4. Tiles

### 4.1 Stack

| Part | Choice | License |
|---|---|---|
| Renderer | MapLibre GL JS, lazy-loaded with the `/map` route (about 250 kB gzip; verify). Needs WebGL, which every supported browser has. | BSD-3-Clause |
| Tile format | PMTiles: a single-file tile archive read with HTTP range requests | BSD-3-Clause |
| Basemap | Protomaps basemap (vector tiles built from OpenStreetMap) with its light style, recolored to the app's tokens | Style and tooling BSD-3-Clause (verify); data ODbL |
| Fonts (glyphs) and sprites | Copies of the basemap's glyph PBFs and sprite sheets, shipped in the server image and served by the API | Per font (verify; typically SIL OFL) |

### 4.2 Where the tiles come from

The browser asks one host for tiles: the user's server, at `GET /api/tiles/{name}` with a `Range` header. The server answers from one of the sources below. A full-planet archive is on the order of 100 GB or more (verify), so it cannot be the default.

| Level | What | Size (verify) | Where it lives | How it gets there |
|---|---|---|---|---|
| 0. World, low detail | Zoom 0–6: coastlines, countries, major cities, main water | 20–60 MB | Inside the server image, served from local disk | Ships with every release. The map works immediately after setup with no download and no bucket read. |
| 1. Regional extracts | Zoom 0–12 or 0–14 for chosen regions | 50 MB–2 GB per region | The user's bucket under `tiles/`, served through the server | An owner picks a bounding box or a country in Settings › Map. The worker downloads the extract with the `pmtiles extract` tool from the Protomaps build host and writes it to the bucket. Or the owner uploads a `.pmtiles` file they built elsewhere. |
| 2. Full planet | The whole planet archive | 100+ GB | The user's bucket under `tiles/` | Same two routes as level 1, for owners willing to store it |

One interpretation to flag: the decision says tiles are "served from the user's bucket". Level 0 is served from the server's own disk instead, because it ships with the software, is identical for everyone, and reading it from a bucket would add cost and latency for no benefit. Optional extracts follow the decision exactly.

Rules:

- **No third-party tile requests from the browser, ever.** There is no setting to point the map at an external tile URL. The Content-Security-Policy `connect-src` is `'self'`.
- **Downloading an extract is a request from the server to a third party**, made only when an owner asks. The dialog names the host and says that the host will learn the bounding box requested. The upload route avoids even that.
- **Tile archives are stored unencrypted in the bucket.** They are public map data. The storage provider can see which byte ranges the server reads, which reveals roughly which regions are being viewed. The server keeps a local range cache (default cap 1 GB, LRU) that removes most repeat reads. An owner who does not accept that leak can set `OPENPHOTOS_TILES_DIR` and keep extracts on the server's disk instead.
- The server resolves a tile request to the most detailed archive that covers it. Above the available zoom, MapLibre overzooms the last available tiles; markers, clusters and thumbnails still render at full precision. A small note reads "Detailed map not installed for this area"; owners get a link to Settings › Map.
- Tile responses carry `Cache-Control: private, max-age=604800` so the browser cache serves repeat views.
- Bucket traffic caused by tiles appears on the storage usage page with everything else.

### 4.3 Style

- One light style and one dark style, derived from the Protomaps light/dark flavors with land, water and label colors mapped to the existing tokens (`src/App.css:5`).
- Labels in the user's language where the tiles carry it, falling back to the local name.
- No points of interest or business labels at any zoom. The map is a backdrop for photos.

## 5. Reverse geocoding on the server

Turning coordinates into "Palolem, Goa, India" without calling an external service. It runs in the worker as the `place` stage of the upload pipeline ([03 section 9.2](./03-architecture.md#92-stages)).

| Item | Choice |
|---|---|
| Data | GeoNames `cities500` (populated places with population ≥ 500; about 200,000 rows; verify), plus `admin1CodesASCII` and `countryInfo` for region and country names. License CC BY 4.0. |
| Packaging | A build script converts the text dumps to a compact binary shipped inside the server image (about 10 MB). No download at runtime. |
| Index | A ball tree over haversine distance (`sklearn.neighbors.BallTree`, already a dependency), built once at worker start (measure; expected well under a second). |
| Rule | Assign the nearest place within 30 km, preferring larger places when two are within 2 km of the photo. Beyond 30 km (open sea, wilderness): assign region and country only if within the country's rough extent, else "Remote location" with coordinates. |
| Throughput | ≥ 20,000 lookups per second; it is never the slow stage. |
| Storage | `Asset.placeId`; `Place` rows only for places that have photos. |
| Place search | The set-location dialog and the search box query the gazetteer through `GET /api/places/search?q=`, backed by a trigram index. |
| Updates | The data file is versioned by date with each release. A new file triggers a background re-geocode; user-renamed and user-set places are untouched. |
| Timezones | Optional later addition: a timezone-boundary lookup to infer `tzOffsetMin` from GPS for `exif-no-tz` photos and for videos ([04 section 8](./04-browse-sort-filter.md#8-empty-and-edge-states)). Data size and license to verify. |

Limits to state in the docs: city-level only. No street addresses, no venue names, and a photo taken in a suburb may be labelled with the neighboring town. Country borders are approximated by nearest city, so photos near a border can get the wrong country; the user can correct the place on a photo, which leaves `gps` unchanged and stores a `placeOverride`.

A higher-detail geocoder is out of scope for v1.0.

## 6. Photos without location

- **Finding them.** Place facet › "No location"; a pill on the map ("311 without location ▸"); a row in Places.
- **Set location (single or bulk).** Select photos → "Set location" (`L`). A dialog with:
  - a search box over the gazetteer (type "Hampi" → pick),
  - a map to click or drag a pin (works at level 0 detail; finer with better tiles),
  - "Same as…" suggestions: the location of the nearest-in-time geotagged photo within ±2 hours ("Use Palolem, Goa: taken 14 minutes before"), and recently used locations,
  - lat/lon fields for exact entry.
- **Bulk assist.** In the "No location" view, days are grouped, and each day header offers "Set location for these 23 photos" with the same-day suggestion preselected when one exists.
- **Data.** Writes `gps = {lat, lon, source: 'user'}`. The original file is not modified. The info panel shows "Location set by you" with "Remove". Export writes the user location to the XMP sidecar, not into the original.
- **Remove or correct.** Any photo's location can be edited or cleared the same way. For EXIF locations the original value stays in `Metadata` and "Reset to original" restores it.
- **Never guessed silently.** The app suggests but does not assign locations automatically. A later option (P2) could offer "Apply suggested locations to 180 photos" as an explicit bulk action with review.

## 7. Attribution

| Source | Required text | Where |
|---|---|---|
| OpenStreetMap data (ODbL) | "© OpenStreetMap contributors" with a link to the copyright page | Bottom corner of every map, always visible (MapLibre attribution control, not collapsed on desktop; compact toggle on mobile). The link target is included in the app for offline reading, since the app does not load external pages by itself. |
| Protomaps | "Protomaps" | Same control |
| GeoNames (CC BY 4.0) | "Place names from GeoNames" | Place pages footer, Settings › About, `THIRD_PARTY_NOTICES.md` |
| MapLibre, PMTiles, supercluster | License notices | `THIRD_PARTY_NOTICES.md` and Settings › About |
| Share pages that include a map | Same OSM attribution on the map | Only if "Include location" was chosen for the link |

Links in the attribution control open in a new tab on user click only. The app itself makes no request to those sites.

## 8. Privacy

Location is the second most sensitive data in the library after faces. A geotagged photo of a child's bedroom gives away a home address.

Where coordinates are, stated once: in the original file (encrypted in the bucket) and in the server's Postgres database (plaintext, protected by the host). The storage provider cannot read them; the server operator can.

| Control | Default | Behavior |
|---|---|---|
| **Remove location when sharing** (system share, shared album download) | On | The shared copy is produced by the server without GPS EXIF/XMP tags. For JPEG this is a lossless metadata rewrite (no re-encode); for other formats, strip where ExifTool can write safely, otherwise warn "Location cannot be removed from this file type" and require an explicit choice. For video, location atoms are removed from the proxy and the original is not offered for download unless the sharer allows it. The original in the bucket is never changed. |
| **Remove location when exporting** | Off (an export is the user's own backup) | When on: originals are written without GPS tags, and sidecars omit coordinates and place. |
| **Remove all metadata when sharing** | Off | Strips EXIF, XMP and IPTC except orientation and color profile. |
| **Share dialog disclosure** | Always | Shows what the recipient will get: "Includes: date, camera. Removed: location." with a toggle per item. |
| **Hide locations near…** | Off | The user marks one or more private zones (point + radius, default 300 m), for example home. Photos inside a zone are always shared without location regardless of the toggle, and on share pages their place label is omitted. On the user's own map they display normally. |
| **Sensitive type warning** | On | Sharing a photo typed "ID or card" or "document" ([05](./05-classification-and-search.md#32-starter-category-list)) shows a one-line caution. |
| **Map tile requests** | The user's server only | See 4.2. There is no external tile option. |
| **Share-link pages** | No map | A share page never includes a map or coordinates unless "Include location" was chosen for that link. |
| **URL state** | | Map coordinates in the URL are visible only to signed-in sessions of that library. They are not part of any share. |
| **Between members** | | Each member's coordinates are in their own library. Other members cannot query them. |

Acceptance test: a shared JPEG that had GPS tags contains none when the toggle is on (checked by parsing the output), and its compressed image data is byte-identical to the original's.

Tool for the metadata rewrite: ExifTool, which is already in the worker image for reading metadata. It rewrites JPEG metadata without re-encoding. Verify its behaviour for HEIC, AVIF, PNG and MP4/MOV, and write a test per format.

## 9. Performance targets

Reference setup and method as in [02 section 6.2](./02-product-requirements.md#62-performance-budgets).

| Metric | 10k geotagged | 100k geotagged |
|---|---|---|
| Points request, server time | ≤ 50 ms | ≤ 250 ms |
| Build cluster index in the client worker | ≤ 100 ms | ≤ 600 ms |
| Open `/map` to first markers (tiles in browser cache) | ≤ 500 ms | ≤ 1.5 s |
| Viewport change → clusters updated | ≤ 16 ms worker time | ≤ 30 ms worker time |
| Filter change → clusters updated | ≤ 250 ms | ≤ 500 ms |
| Pan/zoom frame time | ≤ 16.7 ms p95 | ≤ 16.7 ms p95 |
| Time slider drag → map update | ≤ 1 frame behind at 60 Hz | ≤ 2 frames |
| Tile range request, server time (local file or warm cache) | ≤ 20 ms | same |
| Tile range request, server time (bucket, cold) | ≤ 300 ms | same |
| Reverse geocode at upload | ≥ 20,000 lookups/s | same |
| Map route JS (gzip), lazy | ≤ 300 kB | same |
| Memory added by the map route | ≤ 150 MB | ≤ 250 MB |

Tests: a Playwright test opens `/map` with the 100k synthetic library on Chromium, Firefox and WebKit, asserts the marker timing, pans and zooms along a recorded path while tracing frames, and asserts that the only host contacted is the app's own.

## 10. Out of scope for v1

- Street-level reverse geocoding, addresses and venue names.
- Routing, directions, and distance measurement.
- Drawing GPS tracks or importing GPX to place photos (candidate for later; useful for cameras without GPS).
- Satellite or terrain imagery.
- A 3D globe.
- Server-rendered static map images.
- Any external tile source configured in the browser.
