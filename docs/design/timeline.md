# Timeline index and layout

OP-034 builds the data path of the justified timeline ([04 section 3.2](../product-plan/04-browse-sort-filter.md#32-timeline-justified-rows) and [section 5.3](../product-plan/04-browse-sort-filter.md#53-index-and-performance)). OP-035 puts it on screen: the grid, the group headers and the scrubber ("The timeline on screen" below).

The libraries this has to carry hold 100 000 photos and more, many of them large DSLR files. The grid must stay light on the network and the DOM, and load in order near the viewport. So the client never pages through rows to learn what the timeline looks like:

1. `POST /api/timeline/index` sends the whole filtered result once, as about 29 bytes an item (2.9 MB for 100 000, about 1.8 MB gzipped). It holds what layout and placeholders need, and nothing a tile only needs once it is visible.
2. A Web Worker lays it out: justified rows, group headers, the group table and the month table. The main thread receives typed arrays and only reads positions from them.
3. The page renders the rows near the viewport, fetches their full rows (`POST /api/assets/rows`, up to 500 ids a request) and then their thumbnails.
4. The change feed patches the index and the layout one item at a time; bulk changes refetch the index, which is a 304 when nothing in it changed.

The payload format, the ETag and the access rules are in [server/README.md, "Timeline index"](../../server/README.md#timeline-index).

## Modules

| Path | Holds |
|---|---|
| `server/src/openphotos/library/timeline.py` | The index query (quantised in SQL), the encoder, the ETag |
| `server/src/openphotos/api/timeline.py` | `POST /api/timeline/index`, `POST /api/assets/rows` |
| `src/timeline/format.ts` | Decoder (typed-array views over the response, no copy), constants, id and key helpers, a test encoder |
| `src/timeline/groups.ts` | Day, month and year keys from the index key; calendar arithmetic |
| `src/timeline/layout.ts` | The layout engine: full layout and patches |
| `src/timeline/protocol.ts`, `layout.worker.ts` | The worker's message handler and its entry file |
| `src/timeline/layoutClient.ts` | The main thread's handle on the worker, with an in-process fallback |
| `src/timeline/viewport.ts` | Reading a layout: rows in a band, a tile's rectangle, the group or month at a scroll position |
| `src/timeline/indexStore.ts` | The index in memory, with insert, remove and update |
| `src/timeline/indexLoader.ts` | Fetch with ETag, live patches from `/api/changes` and `/api/events`, `fetchRows` |
| `src/timeline/snapshot.ts` | A copy of the index's columns, paired with the layout made from it (OP-035) |
| `src/timeline/useTimeline.ts` | The hook: loader events to layouts, the layout options per mode, the mode per page |
| `src/timeline/navigation.ts` | Arrow keys, Home, End, PageUp and PageDown over justified rows |
| `src/timeline/labels.ts` | Header, tile and month dates (UTC, cached formatters) |
| `src/components/Timeline.tsx`, `TimelineTile.tsx`, `Scrubber.tsx`, `Timeline.css` | The grid, a tile, the scrubber |

## Grouping

The group key is the index key truncated to a day, a month or a year. The key is the capture wall clock (`takenAt.local`, see "Capture date" in the server README), stored as microseconds since 1970-01-01T00:00 as if it were UTC. It is never converted to the viewer's time zone: a photo taken at 23:30 in Tokyo stays on its Tokyo date wherever the library is viewed, and two photos taken at the same local moment in different places land on the same day. The day is `floor(key / 86 400 000 000)`; month and year come from H. Hinnant's `civil_from_days` (integer arithmetic, proleptic Gregorian). No `Date` in a local zone is involved anywhere, and a test runs the same grouping under five time zones, from UTC-11 to UTC+14.

Because the index is in timeline order (key descending), every group is a contiguous run of items.

## Justified rows (day and month)

Within a group the items keep their aspect ratio and every row is scaled to fill the width. The row breaks are chosen by dynamic programming over the group (the Knuth-Plass idea applied to photos, as Google Photos does, rather than Flickr's greedy fill):

- For a row of items `j..i-1` with aspect ratios `a`, the height that fills the width `W` with gaps `g` is `h = (W - g (k - 1)) / sum(a)`.
- Its cost is `ln(h / H)^2` for the target height `H`, multiplied by 8 outside `[0.6 H, 1.6 H]`. The logarithm makes "twice as tall" and "half as tall" equally bad.
- `best[i] = min over j of best[j] + cost(j, i)`. The inner loop stops once a row would be lower than `0.6 H` (more items only make it lower) or holds 64 items, so the work is about `n x` (items per row), linear in practice.

Rules for the awkward cases:

| Case | Rule |
|---|---|
| Last row of a group | Stretched to the width only if that keeps it at most `1.25 H`; otherwise it keeps `H` and is left-aligned. An unfilled last row costs as much as the most stretched filled one, so the search prefers a filled last row near `H` to a few leftovers |
| Very tall pictures (long screenshots, 1:20) | Shown cropped to 1:4 (`MIN_ASPECT`) |
| Panoramas | Capped at `W / (0.6 H)`, so a panorama alone in a row is never lower than `0.6 H` and is cropped beyond that |
| A row of only tall pictures that cannot reach the width under `1.6 H` | Capped at `1.6 H`, left-aligned |
| Unknown size (not processed yet) | Laid out as a square; the update that brings the size lays the group out again |

Every row's height is rounded to whole pixels and every tile's x to a whole pixel; the last tile of a filled row ends exactly at `W`, so rows fill the width to the pixel. Tile widths are computed from the exact (unrounded) height, so a tile's aspect is off by at most half a pixel, which `object-fit: cover` hides.

## Year mode

Square tiles of the target size (64 px in the spec), as many columns as fit, the side stretched so the columns fill the width. Each month starts a new row, so a year reads as one block per month.

## What the layout returns

All typed arrays, transferred (not copied) from the worker:

| Array | Per | Meaning |
|---|---|---|
| `tileX`, `tileWidth`, `tileRow` | item | x and width; the row gives y and height |
| `rowTop`, `rowHeight`, `rowFirst`, `rowCount`, `rowGroup` | row | absolute top in px, height, first item, items, group |
| `groupKey`, `groupStart`, `groupCount`, `groupTop`, `groupHeight`, `groupFirstRow`, `groupRowCount` | group | the group table: key, items, offset and height for scrubber jumps; the header is the first `headerHeight` px |
| `monthKey`, `monthTop`, `monthCount` | month | the scrubber's months in every mode (in day mode a month starts at its first day's group) |

`totalHeight` is exact, so the scrollbar and the scrubber never jump. Item `i` is at `tileX[i], rowTop[tileRow[i]]`, `tileWidth[i] x rowHeight[tileRow[i]]`; `viewport.ts` has the binary searches for "rows between two scroll positions" and "group at a position".

## Patches

The index changes one item at a time far more often than in bulk (a favorite, a thumbnail finishing, a date fixed, an upload). The engine keeps each group's layout separately:

- **insert** finds the group by binary search over group starts. If the new item's key is that group's (or the previous or next group's, at a boundary), only that group is laid out again; otherwise a new group is created there.
- **remove** lays out its group again, or drops the group if it was the last item.
- **update** changes the aspect (and key) in place when the item stays in its group; otherwise it is a remove and an insert.
- After the change the flat arrays are rebuilt from the groups, which is a copy (a few milliseconds at 100 000), not a layout. More than 256 operations at once lay everything out again.

Tests apply 300 random operations (new days, removals of a group's last item, sizes arriving, dates moving) one at a time in each mode and check that the result equals a full layout of the same data, array for array.

## The worker

A tiny request/response protocol over `postMessage` (`protocol.ts`), not Comlink: three message types (`load`, `layout`, `patch`) do not need a dependency, a licence review or a notice. Each request has an id; replies come back in order with the same id and the result's buffers in the transfer list.

`TimelineLayoutClient` creates the worker with `new Worker(new URL('./layout.worker.ts', import.meta.url), { type: 'module' })`. Vite emits it as its own file under `/assets/`, served from the app's origin, so the strict CSP (`default-src 'self'`, which `worker-src` falls back to) allows it; no `blob:` or `data:` worker is involved, and `npm run check:csp` is unchanged. Where `Worker` does not exist (jsdom, very old browsers) or the worker dies, the client runs the same engine in-process, replaying the last load, the options and the patches since, so pending calls still resolve.

## Measurements

From `src/timeline/layout.perf.test.ts` (100 000 items shaped like the owner's library: sessions and bursts over many years, mostly 3:2 frames in both orientations, phone shots, panoramas, screenshots, 5 % videos; 14 825 days, 24 630 rows at 1440 px). Best of three runs on a laptop (Windows, Node 24); the test's budgets, enforced on the CI runner, are in the last column.

| Step | Laptop | CI budget |
|---|---|---|
| Decode the payload (2.94 MB) into the index store | 2 ms | 100 ms |
| Load and lay out, day mode, 180 px rows | 140 ms | 500 ms |
| Lay out again at a new width | 135 ms | 500 ms |
| Month mode, 110 px rows | 105 ms | 500 ms |
| Year mode, 64 px squares | 25 ms | 300 ms |
| Insert or remove one item (patch, then rebuild the arrays) | 13 ms | 50 ms |

All of it runs in the worker, so none of it is main-thread time. The server side (`tests/library/test_timeline_api.py`, 100 000 rows in Postgres) is reported in the CI log.

## Filters and sort (OP-037)

`src/filters/model.ts` is the one description of a filtered view: the state, its URL form (`parseFilters`, `writeFilters`), the server's body (`toServerFilter`) and the chips. The URL is the source of truth, so Back, Forward, reload and a shared link all restore a view; unknown values are dropped, reported once and removed from the address. Parameters: `q`, `y`, `m`, `from`, `to` (inclusive; the server's `takenTo` is the day after), `otd`, `type`, `make`, `cam`, `lens`, `loc`, `ft`, `orient`, `by`, `sort`.

- **One loader per view.** `ServerLibraryStore.timeline` keys its loaders by list, filter and order and keeps the six most recent, so going back to a view revalidates its index with the ETag (a 304). While another view loads, the last layout stays on screen.
- **Live changes.** A changed row is patched in only when the row itself shows whether it matches and the order is the index's own (`patchable`). For camera, lens, location, orientation, RAW, screenshot and Added by, and for every other order, a change refetches the index.
- **Scroll anchor.** The first visible photo keeps its place when the new view has it; otherwise the new view starts at its top.
- **Orders.** By upload date the index's keys are upload times (`X-OpenPhotos-Index-Key: uploaded`), so the headers group by upload day. By name or size the layout mode is `flat`: one group, no headers and no month table, so no scrubber. (The index carries neither names nor sizes, so letter or size headings would need a server change.)
- **Counts.** `POST /api/facets` takes the same body without the order, 150 ms after the last change; the previous counts stay until the next arrive.
- **Selection** is by id and outlives a filter change. Items the filter hides are not acted on, and a line says how many there are.

## The timeline on screen (OP-035)

Photos, Favorites, albums and shared albums show the timeline; the Trash and the album picker keep the paged grid, and so does a server without the index endpoint (a 404 or 405 falls back to it).

**Data.** The store (`ServerLibraryStore.timeline(query)`) keeps one `TimelineIndexLoader` per list, the six most recent, fed by the store's own event stream (one `EventSource` for everything). `useTimeline` owns a `TimelineLayoutClient` per loader: on `reset` it loads the columns and lays out, on `patch` it sends the ops, and on a width or mode change it lays out again. Each committed layout comes with a `TimelineSnapshot`, a copy of the index columns taken when the layout was asked for, so a tile never shows the next item for the frame between a patch and its layout. Writes the user makes (trash, unfavorite in Favorites, remove from an album) take the ids out of the loaders at once (`removeIds`, one compaction pass for a whole selection); the change feed confirms later.

**Rendering.** The page scrolls (window scrolling, as before). The grid is one absolutely positioned box of `totalHeight`; groups are positioned with `top` and hold their sticky header and their rows; tiles are `translateX` inside a row. Only the rows within a screen above and below the viewport are in the DOM (50 to 60 tiles on a 1280 by 720 window), and the window moves when the viewport comes within a quarter screen of its edge, not on every scroll event. A tile is its index colour until its row arrives, then its ThumbHash, then the thumbnail.

**Rows and thumbnails.** Rows (`POST /api/assets/rows`) are fetched for the tiles within a screen of the viewport, at most every 32 ms while scrolling slowly, and not at all while the thumbnail queue is paused by a fast scroll or fling; the store remembers 4 000 of them and lets the oldest go. Thumbnails keep the existing queue: six at a time, nearest first, cancelled when out of view, paused on fast scrolling. Tiles taller and wider than 200 px use `thumb_m` alone; smaller ones `thumb_s` with `thumb_m` for 2x screens.

**Groups.** Day (180 px rows; 110 px on phones), month (110 px) and year (64 px squares). The switch is remembered per page (`localStorage`, `openphotos.timeline.group.<page>`). Before a new layout is committed the first row below the header is remembered by id and offset, and the new layout puts it back at the same offset (mode switch, resize, live inserts above the viewport). Day and month headers have a select box over the whole group, loaded or not, with a mixed state.

**Scrubber.** A fixed track at the right edge, laid out from `monthTop` and `totalHeight`: year labels and month ticks (thinned so they do not touch), a thumb at the scroll position (moved in whole pixels, on its own layer), a month bubble while dragging or hovering. A click jumps at once; dragging jumps once a frame. It is a vertical `slider` for the keyboard (up and down a month, PageUp and PageDown a year, Home, End) with the month as `aria-valuetext`. On phones it is a thin strip that shows its labels only while dragged, above the tab bar.

**Keyboard and selection.** The grid keeps one tab stop (roving `tabindex`). Left and right go through reading order; up and down to the nearest centre in the next row; Home and End the row (with Ctrl, the timeline); PageUp and PageDown a screen; Alt with up or down the previous or next group. Space, Shift ranges, long press and Ctrl+A work over the index, so a range or Ctrl+A covers items whose rows are not loaded; bulk actions that need rows (favorite, download of up to 500) load them first. Groups are `rowgroup`s named by a header row (`rowheader` with the date, `gridcell` with the select box); `aria-rowcount` and `aria-rowindex` count header and tile rows.

**Viewer.** Previous and next go through the whole index; the rows three either side of the open photo are fetched ahead, and a far step (Home, End, a deep link) fetches its row first.

## Views: timeline, list and bento (OP-038)

The three views are layouts of one index, drawn by one component (`Timeline.tsx`), so the window of rendered rows, row fetching, the scroll anchor, selection, live patches and the viewer's order exist once. The layout options carry a `style` beside the grouping `mode`:

| Style | Layout | Grouping | Drawn as |
|---|---|---|---|
| `justified` | rows of equal height (above) | day, month, year, or `flat` | tiles |
| `list` | one row per item: 48 px, 36 px compact, 56 px with two lines below 720 px of content | `flat` | `ListView.tsx` rows under a sticky column header |
| `bento` | tiles of 1x1, 2x1, 1x2 and 2x2 square cells | month for date orders, else `flat` | tiles, cropped |

**State.** `view=list` or `view=bento` in the URL (nothing for the timeline) wins (`filters/viewMode.ts`). The last view chosen is remembered per page type in `localStorage` (`openphotos.view.<destination>`) and written into the address on arrival; Back to an address without `view` shows the timeline. Map is its own route (`/map`, `/albums/:id/map`), so the switcher navigates there with the filters.

**Switching.** The first visible photo stays where it was; if that row was partly above the headers it is brought below them, and the same photo stays the anchor until the page is scrolled, so going back and forth does not drift.

**Bento packing** (in the worker, `layout.ts`). Columns: 2 below 480 px of content, 4 below 768, 6 below 1280, else 8; gap 8 px. An item asks for a size from itself alone: favorite 2x2; video 2x2 if it is the first of its group, else 2x1; aspect at least 1.8, 2x1; at most 0.7, 1x2 (1x1 at two columns); otherwise 1x1, with one in seven (FNV-1a of the id) 2x2. Items are placed in one pass, each at the first free cell at or after the one before it, so reading, DOM and keyboard order are the timeline's order and there are no holes before a group's last item. Where a two-column tile does not fit, the one-column tile to its left takes the free cell; where there is none, the large tile is one column wide. This differs from the spec's dense packing, which moves an item up to a row earlier and so shows items out of order. A tile taller than `thumb_m` can fill (over 400 px each way) loads the preview; originals are never loaded.

**List.** An ARIA `grid`: `columnheader`s with `aria-sort`, rows named by file name and date, one tab stop that moves by cell. Columns that do not fit are left out, the least needed first. Column widths, hidden columns and compact rows are kept in `localStorage` (`openphotos.list`). The columns come from the rows (`bytes`, `cameraMake`, `cameraModel`), which the client has only for items near the screen. No location is shown.

**Not done.** The view and the list's choices are not stored on the server (there is no settings endpoint), there is no `at=` anchor in the URL, and the list has no Place, Lens or Tags columns (rows do not carry them), sorting by length or type (the server has no such order) or day separators.

### Measured

`e2e/timeline.perf.spec.ts` (`npm run e2e:perf`, one browser at a time) mocks the server with the 100 000-item library of the layout benchmark and scrolls 120 px a frame for 240 frames. Frame time is each frame's main-thread work, from its `requestAnimationFrame` callback to the first task after it (by then style, layout and paint are done), so it does not depend on the display's refresh rate. The spec also scrolls a plain tall page in the same tab, to show the engine's own floor on the machine, and asserts p95 of at most 16.7 ms (where the floor itself is over that, the timeline may add at most 8 ms to it). During a fling (two screens every 16 ms with wheel events, 1.5 s) it counts thumbnail and row requests; then it clicks the scrubber and times until the target month's tiles are on screen.

On the laptop (Windows 11), in ms:

| Engine | Frame work p50 / p95 | Plain page p95 | Tiles in the DOM (max) | Fling: thumbnails / row ids | Scrubber jump |
|---|---|---|---|---|---|
| Chromium | 0.7 / 4.8 | 0.5 | 54 | 0 / 0 | 39 ms |
| Firefox | 1 / 12 | 1 | 54 | 0 / 34 | 1 ms |
| WebKit | 29 / 41 | 16 to 33 | 54 | 0 / 34 | 63 ms |

The same spec runs the list and the bento grid (OP-038) with the same budgets. Chromium on the same laptop:

| View | Frame work p50 / p95 | Items in the DOM (max) | Fling: thumbnails / row ids | Scrubber jump |
|---|---|---|---|---|
| List | 0.9 / 9.7 | 46 | 0 / 0 | none (plain scrollbar) |
| Bento | 1 / 9.7 | 60 | 0 / 0 | 50 ms |

On the CI runner (GitHub's ubuntu-latest, the `e2e:perf` step of `ci.yml`, which prints `timeline perf {...}`):

| Engine | Frame work p50 / p95 | Plain page p95 | Tiles in the DOM (max) | Fling: thumbnails / row ids | Scrubber jump |
|---|---|---|---|---|---|
| Chromium | 0.4 / 2 | 0.3 | 54 | 0 / 0 | 31 ms |
| Firefox | 2 / 4 | 1 | 54 | 0 / 0 | 1 ms |
| WebKit | 4 / 6 | 1 | 54 | 0 / 0 | 26 ms |

Playwright's WebKit on Windows takes about 30 ms a frame to scroll a plain page, so its laptop numbers say little about Safari. In Firefox the scrubber was the cost: its thumb moved by a fraction of a pixel every frame over 100 000 items, repainting the track; moving it in whole pixels on its own layer took p95 from 21 ms to 12 ms.

### Left for later

- Place labels in the headers (the index has no place yet).
- The group switch scrolls away with the page header; a pinch or Ctrl+wheel gesture could switch modes in place.
- The album picker ("Add photos") still uses the paged grid.
- Ctrl+A over a very large index selects everything at once with no confirmation.
