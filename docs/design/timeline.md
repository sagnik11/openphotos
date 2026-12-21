# Timeline index and layout

OP-034 builds the data path of the justified timeline ([04 section 3.2](../product-plan/04-browse-sort-filter.md#32-timeline-justified-rows) and [section 5.3](../product-plan/04-browse-sort-filter.md#53-index-and-performance)). OP-035 wires it into the grid, the headers and the scrubber. Nothing here is on screen yet.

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

## What OP-035 needs to do

- Create one `TimelineIndexLoader` per filter (Photos, Favorites, an album; later the filter bar's state) and one `TimelineLayoutClient`. On `reset`, `client.load(index.layoutColumns())` then `client.layout(options)`; on `patch`, `client.patch(ops)`. Lay out again on resize (debounced) and on a mode change.
- Pass the store's event stream to the loader (`events`) instead of opening a second `EventSource`; the connector shape is `TimelineEventsConnector`.
- Render with `@tanstack/react-virtual` (or the existing row window) over `rowTop` and `rowHeight`; headers at `groupTop`; sticky headers from `groupAtY`.
- For the rows in view plus overscan, call `fetchRows` for ids without a row (keep rows in a cache by id, as the store does), then build `srcset` from `variants` as today. Placeholders come from the index (`colorOf(index.colors[i])`) until the row's ThumbHash arrives.
- Badges from `flags`: video and duration (`durations[i]`), "RAW" for `FLAG_PAIR` or `FLAG_RAW`, no favorite toggle on `FLAG_FOREIGN`.
- Keep the anchor on mode change: remember the first visible item's index, lay out, scroll to `tileRect(layout, index).y`.
- The scrubber reads `monthKey`, `monthTop` and `monthCount`.
