# 04. Browse, sort and filter

Back to [index](./README.md). Previous: [03 Architecture](./03-architecture.md). Next: [05 Classification and search](./05-classification-and-search.md).

This is the spec for the owner's request for "the easiest sorting with Date, month, location, people and others", and for the views decided in [11 Q17](./11-decisions.md): justified-row timeline, list view, bento grid and a modal viewer. It covers the view switcher, each view, the scrubber, sorting, the filter bar, URL state, query parsing, edge cases and the keyboard model. The graph view has its own spec in [12](./12-graph-view.md) and the map in [07](./07-map-and-places.md); both use the filter state defined here. Built in Phase 3 ([08](./08-roadmap.md)); the Place names, Tags and People facets light up as Phases 4, 5 and 6 land.

## 1. Design rules

1. **One filter state, five lenses.** Timeline, list, bento, map and graph all show the same filtered set. Photos, Favorites, an album, a person, a place and a search result are that set with a different filter. There is one implementation of filtering, selection and keyboard handling.
2. **Every filter is a visible chip.** Nothing narrows the view without a chip that says so and can be removed.
3. **Zero-result paths are prevented, not reported.** Facet values that would produce zero results under the current filters are shown disabled with a count of 0, so the user rarely reaches an empty grid.
4. **The URL is the state.** Any view can be bookmarked, reloaded, opened on another signed-in device, and stepped through with back/forward.
5. **Two actions to any slice.** From the unfiltered timeline, any single-facet slice (a month, a place, a person, a camera) is reachable in at most two clicks or key presses.
6. **The existing design system is kept.** Palette, Manrope and the soft utility tone in `src/App.css` are the system ([11 Q18](./11-decisions.md)). New components are built from the same tokens.

## 2. Wireframe

Desktop, ≥ 60rem. The sidebar is the existing one (`src/App.tsx:28`) with more entries.

```
┌──────────────┬──────────────────────────────────────────────────────────────────────┬──────┐
│ OpenPhotos   │ [ Search photos, people, places…                  Ctrl K ] [+ Upload] │      │
│              ├──────────────────────────────────────────────────────────────────────┤ 2026 │
│ ▣ Photos     │ [Date ▾] [Place ▾] [People ▾] [Type ▾] [Tags ▾] [Camera ▾] [More ▾]   │  ·   │
│ ♡ Favorites  │        [▦ Timeline | ☰ List | ◫ Bento | ◍ Map | ⌬ Graph]  Sort: Newest ▾│  ·   │
│ ▤ Albums     ├──────────────────────────────────────────────────────────────────────┤ 2025 │
│ ☺ People     │ (Year: 2024 ✕) (Place: Goa ✕) (Looks like: beach ✕)   Clear all       │  ·   │
│ ⚑ Places     │ 214 items                                          Group: Day ▾       │  ·   │
│ ◍ Map        ├──────────────────────────────────────────────────────────────────────┤ 2024 │
│ ⌬ Graph      │ Sat 14 Dec 2024 · Palolem, Goa                        ☐ Select day    │ ●Dec │
│ # Tags       │ ┌────────┐┌─────────────┐┌───────┐┌──────────┐┌────────┐             │  ·   │
│ ─────────    │ │        ││         ▶0:42││       ││      RAW ││        │             │  ·   │
│ ↗ Shared     │ └────────┘└─────────────┘└───────┘└──────────┘└────────┘             │ 2023 │
│ ⧉ Duplicates │ ┌───────────┐┌───────┐┌──────────────┐┌────────┐                     │  ·   │
│ ⌫ Trash      │ │           ││       ││              ││        │                     │  ·   │
│ ─────────    │ └───────────┘└───────┘└──────────────┘└────────┘                     │ 2022 │
│ In your      │                                                                      │  ·   │
│ bucket       │ Fri 13 Dec 2024 · Agonda, Goa                         ☐ Select day    │  ·   │
│ 312 GB       │ ┌──────┐┌────────────┐┌─────────┐                                    │ 2021 │
│ Encrypted ✓  │ │      ││            ││         │                                    │  ·   │
│              │ └──────┘└────────────┘└─────────┘                                    │ 2019 │
└──────────────┴──────────────────────────────────────────────────────────────────────┴──────┘
  sidebar        top bar, filter bar + view switcher, chip row, current view            scrubber
```

Open facet popover (Date shown):

```
┌ Date ─────────────────────────────────┐
│ ( ) Any time                          │
│ ( ) Today   ( ) Last 7 days           │
│ ( ) Last 30 days   ( ) This year      │
│ ─────────────────────────────────     │
│ Year     2025 (3,104) 2024 (5,220) …  │
│ Month    J F M A M J J A S O N D      │
│          ▁▂▁▃▇▅▂▁▁▂▃█  (bars = count) │
│ ─────────────────────────────────     │
│ From [2024-06-01]  To [2024-08-31]    │
│ ☐ On this day in any year             │
│ ☐ Date uncertain only (37)            │
└───────────────────────────────────────┘
```

Mobile, < 60rem: a bottom tab bar (Photos, Search, Albums, Map, More) replaces the sidebar, which fixes the missing navigation described in [01 B16](./01-current-state.md#additional-findings). The facet buttons collapse into one "Filters (n)" button that opens a full-height sheet with the same groups. The view switcher becomes a single button that opens a menu. Chips stay visible in a horizontally scrolling row. The scrubber stays on the right edge and expands on touch.

The sidebar footer shows bytes stored in the bucket and the text "Encrypted" with a link to the storage page. It replaces the invented meter in `src/App.tsx:28`.

## 3. Views

### 3.1 View switcher

A segmented control with five options. It is a `radiogroup`; each option has an icon and a text label (the label is visually hidden below 80rem but always present for assistive technology).

| Option | Where it goes | URL |
|---|---|---|
| Timeline (default) | Same route | `view` omitted |
| List | Same route | `view=list` |
| Bento | Same route | `view=bento` |
| Map | `/map` with the current query string | [07](./07-map-and-places.md) |
| Graph | `/graph` with the current query string | [12](./12-graph-view.md) |

Rules:

- Switching never changes filters, search text, sort or selection.
- Switching between timeline, list and bento keeps the first visible item at the top (the `at` anchor in section 6).
- From Map or Graph, the first three options return to the route the user came from, or `/photos` if they arrived directly.
- The last choice among timeline, list and bento is remembered per destination type (Photos, album pages, person pages, place pages, search results) in the user's settings on the server, so it follows the user across devices. A `view` in the URL always wins.
- All three in-route views read the same data: a compact index from the server (section 5.3) and thumbnails by id. Selection, the selection bar, drag-to-album and the keyboard model are shared code.

### 3.2 Timeline (justified rows)

**Grouping.**

| Mode | Header | Tile size | Purpose |
|---|---|---|---|
| Day (default) | "Sat 14 Dec 2024 · Palolem, Goa" | Justified rows, target height 180 px desktop / 110 px mobile | Normal browsing |
| Month | "December 2024 · 412 items" | Justified rows, target height 110 px | Skimming a year |
| Year | "2024 · 5,220 items" | Fixed square tiles, 64 px, one block per month inside the year | Overview; click a month to drop into Month mode |

- The group key is `takenAtLocal` truncated to day, month or year. It is the wall-clock time where the photo was taken, so a 23:30 photo in Tokyo stays on its Tokyo date wherever the library is viewed. No conversion to the viewer's timezone.
- The day header's place label is the most frequent place among that day's photos; with three or more distinct places it reads "Palolem, Goa + 2 more".
- Headers are sticky. "Select day" (or month) toggles selection for the group.
- Changing mode keeps the first visible photo anchored at the top of the viewport.
- Pinch (touch) or `Ctrl`+wheel steps between Year ↔ Month ↔ Day. The Group menu does the same without a gesture.
- When sort is not by a date, grouping is off and the grid is a flat list (see section 4).

**Layout and virtualization.**

- Justified rows: within a group, items keep their aspect ratio and each row is scaled to fill the width. Row breaks are computed in the layout worker from the `width`/`height` in the index, so layout never waits for images.
- The layout worker returns a group table (`key`, `count`, `offsetPx`, `heightPx`). `@tanstack/react-virtual` renders only the rows near the viewport plus one screen of overscan each way.
- Tiles load `GET /api/assets/{id}/thumb`. Each tile has a dominant-color placeholder from the index, shown until the image decodes. Requests for tiles that scrolled out of view before loading are cancelled.
- Videos show a play glyph and duration in the corner; hovering for 500 ms plays the first seconds muted from the proxy (never on touch, never under reduced motion or data-saver). RAW files show a small "RAW" badge; a RAW + JPEG pair is one tile.
- Reading order is left-to-right, top-to-bottom, which is chronological. This is the reason for replacing CSS columns, which read down each column (`src/App.css:12`).
- Total scroll height is exact because every group height is known before rendering, so the scrollbar and scrubber positions are stable.

**Scrubber.**

- A vertical track on the right edge showing year labels, with a tick per month. Tick spacing is proportional to scroll height, so a month with many photos takes more track.
- Hover or drag shows a bubble: "Dec 2024". Releasing scrolls there. During a drag the grid shows placeholders and updates at most once per frame.
- Keyboard: the scrubber is a `slider` with `aria-valuetext` set to the month label. ↑/↓ move a month, PageUp/PageDown a year, Home/End to the ends.
- The scrubber reflects the filtered set. Months with no results have no tick.
- A non-drag alternative exists for WCAG 2.5.7: the Date facet's year and month lists, and the "Jump to date" command (`G` then `D`).
- The scrubber is also shown in bento view. List view uses a normal scrollbar plus "Jump to date".

### 3.3 List view

A dense table for finding, sorting and cleaning up. It is also the easiest view to use with a screen reader.

```
┌───┬────┬──────────────────────┬──────────────────┬───────┬────────┬───────────┬────────┬──────────────┬──────────────┐
│ ☐ │    │ Name ▲               │ Date taken       │ Type  │ Size   │ Dimensions│ Length │ Place        │ Camera       │
├───┼────┼──────────────────────┼──────────────────┼───────┼────────┼───────────┼────────┼──────────────┼──────────────┤
│ ☐ │ ▢  │ DSC_0412.NEF  +JPEG  │ 14 Dec 2024 17:42│ RAW   │ 48.1 MB│ 6048×4024 │        │ Palolem, Goa │ Nikon Z 6    │
│ ☑ │ ▢  │ IMG_2231.HEIC        │ 14 Dec 2024 17:40│ HEIC  │ 2.3 MB │ 4032×3024 │        │ Palolem, Goa │ iPhone 15    │
│ ☐ │ ▢▶ │ VID_0098.MOV         │ 14 Dec 2024 17:31│ Video │ 212 MB │ 3840×2160 │ 0:42   │ Palolem, Goa │ iPhone 15    │
└───┴────┴──────────────────────┴──────────────────┴───────┴────────┴───────────┴────────┴──────────────┴──────────────┘
```

| Aspect | Spec |
|---|---|
| Columns | Select, thumbnail (40 px), Name, Date taken, Type, Size, Dimensions, Length, Place, Camera. Optional through a column chooser: Uploaded, Lens, Tags, People, Albums, Date source, File hash. |
| Row height | 48 px; a "Compact" option gives 36 px with a 28 px thumbnail. Touch layouts keep 48 px. |
| Sorting | Clicking a header sorts by that column and sets `sort` (section 4). Sortable: Name, Date taken, Uploaded, Size, Length, Type. A second click reverses. The sorted header has `aria-sort`. Place, Camera, Tags and People are not sortable; they are filterable, and clicking a value in a cell adds that filter. |
| Grouping | None by default. With a date sort, an option "Show day separators" inserts group rows. |
| Data | Rows come from `POST /api/assets/query` in pages of 200 with keyset pagination on the sort key. The row order equals the index order, so anchors and viewer stepping match the other views. |
| Virtualization | Rows are virtualized; the header row is sticky. Column widths are resizable by drag and by keyboard (`Alt`+←/→ on a focused header), stored per user. |
| Small screens | Below 48rem the table becomes two-line rows: thumbnail, name, and a second line with date · size · place. The column chooser decides what the second line shows. |
| Semantics | `role="grid"` with `row`, `columnheader`, `gridcell`; `aria-rowcount` is the total, not the rendered count. Each row's accessible name is the file name plus date. |
| Actions | Enter opens the viewer. Selection, the selection bar and single-key actions are the same as the timeline. `F2` renames (edits the caption; file names are not changed). |

### 3.4 Bento grid

A grid of mixed tile sizes that gives a month or an album a designed look. It crops photos to fit tiles, unlike the timeline, which never crops.

```
┌───────────────┬───────┬───────┬───────────────┐
│               │       │       │               │
│     2 × 2     │ 1 × 1 │ 1 × 1 │     2 × 1     │
│               ├───────┼───────┼───────┬───────┤
│               │ 1 × 2 │ 1 × 1 │ 1 × 1 │ 1 × 1 │
├───────┬───────┤       ├───────┴───────┼───────┤
│ 1 × 1 │ 1 × 1 │       │     2 × 1     │ 1 × 1 │
└───────┴───────┴───────┴───────────────┴───────┘
```

| Aspect | Spec |
|---|---|
| Grid | Square cells with an 8 px gap and the existing corner radius. Columns: 2 below 30rem, 4 to 48rem, 6 to 80rem, 8 above. |
| Tile sizes | 1×1, 2×1 (wide), 1×2 (tall), 2×2 (feature). |
| Size rule | A pure function of the item, so the layout is identical on every visit and every device with the same column count. In order: favorite → 2×2; video → 2×2 if it is the first video in its group, else 2×1; aspect ratio ≥ 1.8 → 2×1; aspect ratio ≤ 0.7 → 1×2; otherwise 1×1, except that one in every seven remaining items (chosen by a hash of the asset id) is promoted to 2×2. At 2 columns, 2×2 and 2×1 both span the full width and 1×2 becomes 1×1. |
| Packing | Row-major dense packing computed in the layout worker (the same result as CSS `grid-auto-flow: dense`, but computed ahead so heights are known for virtualization). An item may move at most one row earlier than its chronological position to fill a hole. |
| Order | DOM order and keyboard order are chronological. Visual order can differ from it by at most the one-row adjustment above. |
| Grouping | By month for date sorts, with the same sticky headers as the timeline. No grouping for other sorts. |
| Cropping | `object-fit: cover`, centred. When face grouping is on, the crop centre moves toward the largest face box (P1). Panoramas wider than 3:1 in a 2×1 tile are letterboxed on the dominant colour instead of cropped. |
| Tile content | Image, favorite mark, video duration, RAW badge. On hover or focus a caption strip shows the date and place. |
| Use | Available everywhere through the switcher. It is the suggested default for album pages and Favorites (a one-time hint, not a forced change). |
| Performance | Same budgets as the timeline. 2×2 tiles request the 2048 px preview only when the tile is wider than 384 CSS px; otherwise the 256 px thumbnail is used for every tile. |

### 3.5 Modal viewer

Opening any item, from any view including Map and Graph, shows it in a modal viewer layered over that view. It replaces the non-modal `<dialog open>` at `src/App.tsx:34`.

```
┌────────────────────────────────────────────────────────────────────────┬───────────────────────┐
│ ✕  IMG_2231.HEIC                         ♡  ⤓  ↗ Share  ⌫  ⓘ          │ Info                  │
│                                                                        │ Sat 14 Dec 2024 17:40 │
│  ‹                                                                  ›  │ Date from camera      │
│                         (photo, video or RAW preview)                  │ Palolem, Goa  [map]   │
│                                                                        │ iPhone 15 · 24 mm     │
│                                                                        │ f/1.8 · 1/120 · ISO 64│
│                                                                        │ People: (Priya) (+)   │
│                                                                        │ Tags: [beach] ⟨sunset⟩│
│ ▢ ▢ ▢ ▣ ▢ ▢ ▢ ▢   filmstrip                                  12 / 214 │ 2.3 MB · 4032×3024    │
│                                                                        │ Encrypted in bucket   │
└────────────────────────────────────────────────────────────────────────┴───────────────────────┘
```

| Aspect | Spec |
|---|---|
| Element | A `<dialog>` opened with `showModal()`. The page behind is inert. Focus moves to the close button, is trapped, and returns to the originating tile, row, marker or node on close. Labelled by the file name or caption. |
| Addressing | The query parameter `open=<assetId>` on the current route. Reloading reopens the same item over the same filtered view. Opening pushes one history entry; stepping with arrows replaces it; Back closes the viewer. |
| Order | Previous and next follow the current view's filtered and sorted order. From the map strip or a graph edge, they follow that strip's or edge's list. |
| Photos | The cached 256 px thumbnail is shown immediately, scaled up, then replaced by the 2048 px preview. Zooming past 100% of the preview loads the original if the browser can display its format; otherwise zoom is capped at the preview and a note says so. Zoom with wheel, pinch, `+`/`-`, double-click or double-tap; pan by drag or arrow keys while zoomed. |
| RAW | Shows the developed preview with a "RAW" badge. For a RAW + JPEG pair a toggle switches between the two. Download offers the RAW original. |
| Video | The native `<video>` element with controls, playing the H.264 proxy with range requests; the poster is the preview image. `Space` or `K` play/pause, `M` mute, `←`/`→` seek 5 s while the video has focus (they step items otherwise), `F` fullscreen. No autoplay with sound. If the proxy is not ready the viewer shows "Preparing video" with the poster and offers the original for download. |
| Info panel | Toggled with `I`; open by default on wide screens. Date with its source, place with a mini map, camera and exposure, people chips (when faces are on), tags (suggested and accepted look different, see [05](./05-classification-and-search.md#42-what-the-user-sees)), albums, file size and dimensions, a line stating where the file is stored. Every value that is a facet adds that filter when clicked. |
| Filmstrip | A virtualized strip of thumbnails for the current order, hidden on small screens. |
| Actions | Favorite, add to album, tag, set location, download, share, move to Trash, "More like this" (Phase 5), "Show in graph" (Phase 7). |
| Touch | Swipe left/right steps, swipe down closes, pinch zooms. Each has a button equivalent. |
| Preloading | The previews of the next and previous items are fetched when the current one has loaded. |
| Small screens | Full-screen; the info panel is a bottom sheet. |

## 4. Sort options

| Option | Key | Grouping (timeline, bento) | Notes |
|---|---|---|---|
| Date taken, newest first (default) | `taken-desc` | Day/Month/Year | |
| Date taken, oldest first | `taken-asc` | Day/Month/Year | |
| Date uploaded, newest first | `uploaded-desc` | By upload batch ("Uploaded 3 Dec 2026, 412 items") | Useful right after an upload |
| File name A→Z / Z→A | `name-asc`, `name-desc` | None | Natural sort ("IMG_2" before "IMG_10"), using an ICU collation with numeric ordering in Postgres |
| File size, largest first | `size-desc` | None | For cleaning up |
| Length, longest first | `length-desc` | None | Videos first, by duration |
| Type | `type-asc` | None | List view header only |
| Relevance | `relevance` | None | Only offered, and default, when a "Looks like" semantic term is active |
| Manual | `manual` | None | Only inside a manual album |

Ties always break on `takenAtLocal`, then `id`, so order is stable across reloads and devices.

## 5. Filter bar

### 5.1 Facets

Counts next to each value are computed against all other active filters (not the facet's own), so the user sees how many items each choice would give.

| Facet | Control | Values | Within-facet logic | Available from |
|---|---|---|---|---|
| **Date** | Presets, year list, month strip with count bars, from/to inputs | Any time, today, last 7/30 days, this year; one or more years; one or more months; a custom range; "on this day" | Years and months OR together; range replaces them | Phase 3 |
| **Place** | Searchable tree: Country › Region › City, plus "No location" | Any node selects everything under it | OR | Phase 3 (place names are assigned at upload in Phase 2; pages and map in Phase 4) |
| **People** | Face-thumbnail list with names, search box, "No people" | One or more people; toggle "Any of" / "All together" | OR by default, AND with the toggle | Phase 6. Hidden unless face grouping is switched on |
| **Type** | Checkboxes | Photo, Video, RAW, Screenshot, Document, Panorama, Animated; by format: JPEG, HEIC, PNG, MP4, … | OR | Media kinds and formats in Phase 3; Screenshot/Document in Phase 5 |
| **Tags** | Searchable list, top tags first | Taxonomy and user tags; "Untagged"; option "Include suggested" (default on) | OR by default, AND with a toggle | User tags Phase 3, automatic Phase 5 |
| **Camera** | Two-level list: camera › lens | Make/model, lens | OR | Phase 3 |
| **More** | Menu | Favorites only; Album (one or more); Date uncertain; Orientation (landscape, portrait, square); Has caption; Uploaded in batch; Uploaded by (on shared albums, later) | AND between entries | Phase 3 |

Across facets the logic is always AND. Any chip can be inverted from its menu ("Exclude"), which renders as `Not Place: Goa`. Inversion covers the "everything except screenshots" case without a query language.

### 5.2 Behavior

- Clicking a facet button opens a popover; changes apply immediately (no Apply button). Esc closes and returns focus to the button.
- Active facets show a count badge on their button and one chip per value in the chip row. More than three values of one facet collapse into a single chip, "Place: 5 selected".
- "Clear all" removes every filter and the search text.
- The result count ("214 items") is a polite live region.
- Entry points elsewhere set the same filters: clicking a day header's place, a person's face in the viewer, a camera name in the info panel, a cell in the list view, a node in the graph, or a tag anywhere adds that filter. `Alt`+click replaces the current filters instead of adding.
- Sidebar destinations are saved filters: Favorites is `fav=1`; an album page is `album=<id>`; a person page is `person=<id>`; a place page is `place=<id>`. Each page adds a header (cover, title, actions) above the same view.
- "Save as smart album" in the chip row stores the current filter as an album (Phase 8).
- While a facet request is in flight the previous counts stay visible and the changed chip shows a subtle busy state; nothing flashes or jumps.

### 5.3 Index and performance

Filtering runs on the server. The client holds only the result.

- `POST /api/facets` takes the filter and returns counts for every facet value, each computed against the other facets. It is implemented in SQL over indexed columns of `Asset` plus array columns for tags, people and albums with GIN indexes, using one query per facet run concurrently. A filter is AND across facets of (OR within a facet).
- `POST /api/timeline/index` takes the filter and sort and returns the ordered result as a compact columnar payload: id, aspect ratio, day ordinal, dominant colour and flags (favorite, video, RAW), about 26 bytes per item, compressed in transit. At 100k items that is under 3 MB before compression (measure). It carries an ETag derived from the library revision and the filter, so an unchanged view revalidates with a 304.
- The layout worker in the browser turns the index into justified rows or bento placements and the group table. No layout work happens on the server and none on the main thread.
- Live updates arrive over `/api/events`; the client patches the index for single-asset changes and refetches after bulk changes.
- Budgets from [02 section 6.2](./02-product-requirements.md#62-performance-budgets): facet toggle to updated view and counts ≤ 120 ms at 10k and ≤ 250 ms at 100k on the reference setup; scroll frames ≤ 16.7 ms p95.
- If SQL facet counts miss the budget at 100k, the named fallback is an in-memory bitmap index in the API process (`pyroaring`, MIT; verify), rebuilt from Postgres at start and updated on write.

## 6. URL state

Route plus query string. Parameter names are short and stable; unknown parameters are ignored; invalid values are dropped with a toast "Some filters in this link were not recognized".

| Param | Meaning | Example |
|---|---|---|
| `q` | Free text left after parsing; semantic or name search | `q=beach` |
| `y` | Years, comma-separated | `y=2023,2024` |
| `m` | Months `YYYY-MM`, comma-separated | `m=2024-06,2024-07` |
| `from`, `to` | Inclusive local dates | `from=2024-06-01&to=2024-08-31` |
| `otd` | On this day `MM-DD` | `otd=12-20` |
| `place` | Place ids; `none` for no location | `place=1260607` |
| `person` | Person ids; `none` for no people | `person=018f…a2,018f…b7` |
| `pm` | People match mode: `any` (default) or `all` | `pm=all` |
| `type` | Types and formats | `type=video,raw` |
| `tag` | Tag keys | `tag=dog,beach` |
| `tm` | Tag match mode `any`/`all` | `tm=all` |
| `cam`, `lens` | Camera and lens ids | `cam=12` |
| `album` | Album ids | `album=018f…` |
| `fav` | Favorites only | `fav=1` |
| `unc` | Date uncertain only | `unc=1` |
| `not` | Facet values to exclude, `facet:value` | `not=type:screenshot` |
| `sort` | Sort key from section 4 | `sort=taken-asc` |
| `group` | `day` \| `month` \| `year` | `group=month` |
| `view` | `list` \| `bento`; omitted for timeline | `view=bento` |
| `at` | Scroll anchor: asset id at top of viewport | `at=018f…` |
| `open` | Asset shown in the modal viewer | `open=018f…` |

Routes: `/photos`, `/favorites`, `/albums`, `/albums/:id`, `/people`, `/people/:id`, `/places`, `/places/:id`, `/map`, `/graph`, `/tags`, `/shared`, `/duplicates`, `/trash`, `/settings`, plus `/setup` and `/sign-in`. There are no public routes.

Rules:

- Filter and view changes use `history.pushState`; scroll anchor updates use `replaceState`, throttled to once per second.
- URLs contain ids, never person names or captions.
- These URLs work on any device signed in to the same library. They are not share links: someone without an account gets the sign-in page. Sharing an album with a person's email is the only way another person can open it, and they need an account.
- The address bar holds the filter, but requests to the server send it in a POST body, so search text does not end up in proxy access logs.

## 7. Natural-language query parsing

> Built in a smaller and more careful form: see [search-and-people, section 8.1](../design/search-and-people.md#81-people-places-and-dates-in-the-text), which wins where the two differ. Not built: operators (`key:value`, `-term`), cameras and tags.

The search box accepts free text and turns recognizable parts into the same facet chips as the filter bar. The remainder becomes a semantic "Looks like" term (Phase 5) or, while smart search is off, a file-name, caption and tag substring match.

Parsing runs in the browser so chips appear as the user types. The vocabulary it needs (person names, places present in the library, album names, cameras, tags) comes from `GET /api/search/vocab`, cached and refreshed on change events.

Pipeline, in order, each step consuming the tokens it recognizes:

| Step | Recognizes | Method | Output |
|---|---|---|---|
| 1 | Explicit operators | `key:value` with keys `tag`, `person`, `place`, `camera`, `type`, `album`, `is:favorite`, `has:location`, `-term` for exclusion | Exact facet chips |
| 2 | Dates and ranges | `chrono-node` (MIT) plus custom rules: bare years, "summer 2023", "last christmas", "2019-2021", month names | `y`, `m`, `from`/`to` chips |
| 3 | People | Longest match against user-entered person names (case- and accent-insensitive) | `person` chips |
| 4 | Places | Longest match against places that exist in the library (city, region, country, and common aliases); preposition hints "in", "at", "near" raise priority | `place` chips |
| 5 | Types and flags | Small dictionary: "screenshots", "favorites", "panoramas", "documents", "videos", "raw" | `type`, `fav` chips |
| 6 | Albums, cameras | Exact name match | `album`, `cam` chips |
| 7 | User tags and taxonomy labels | Exact label or synonym match | `tag` chip |
| 8 | Remainder | Stop-words removed | `q` → semantic search, sort by relevance |

Examples:

| Typed | Chips |
|---|---|
| `beach 2024 in goa` | `Year: 2024` · `Place: Goa` · `Looks like: beach` |
| `priya and mom at diwali` | `People: Priya, Mom (together)` · `Looks like: diwali` |
| `screenshots last month` | `Type: Screenshot` · `Date: 1–30 Nov 2026` |
| `videos of the dog -beach` | `Type: Video` · `Tag: dog` · `Not looks like: beach` (exclusion applies only to tags and facets; a negative semantic term is dropped with a note) |
| `nikon z6 portraits 2023` | `Camera: Nikon Z 6` · `Year: 2023` · `Looks like: portraits` |

Rules:

- **The interpretation is always shown.** Chips appear as the user types (debounced 150 ms). Each parsed chip has a small "×" and a "search as text instead" option, which returns its words to the semantic term. This is the recovery path when "Paris" is a person, not a city.
- **Ambiguity.** If a token matches both a person and a place, prefer the person when the library has one by that exact name, and show a one-line hint: "Showing person Paris. Search place Paris instead?"
- **Two people named** with "and"/"with"/"&" set match mode to `all`; with "or" set `any`.
- **"Last summer", "last christmas"** resolve relative to today in the device's locale and hemisphere setting (Settings › Region; default northern). The resolved range is shown in the chip so a wrong guess is visible.
- **Nothing recognized** means the whole string is a semantic query.
- **Smart search off:** the "Looks like" chip is replaced by "Name contains". Owners see a one-line prompt linking to the switch; members see "Smart search is not enabled on this server".
- The parser is a pure function `parse(text, context) → {chips, remainder}` in `src/search/parse.ts`, with table-driven unit tests. English first; the date step uses chrono's locale packs; dictionaries for steps 5 and 7 are i18n resources.

## 8. Empty and edge states

| Situation | Behavior |
|---|---|
| **No EXIF capture date** | `takenAtSource = file-mtime`, using the last-modified time the browser reported at upload. The viewer's info panel shows "Date from file (may be wrong)" with "Fix date". The More menu has "Date uncertain (n)". After an upload with any such files, the summary says "37 photos had no capture date" with a link to that filter. |
| **No date at all** (mtime missing or 1970) | Placed in an "Unknown date" group pinned at the end of the timeline regardless of sort direction. |
| **EXIF date without timezone** (most cameras) | `takenAtSource = exif-no-tz`. Grouped by the wall-clock value as written. No warning, because the local time is what the user expects. `takenAtUtc` stays null; if GPS exists, the offset is inferred from a timezone-boundary lookup on the server (optional, after v1.0) and stored as inferred. |
| **Video dates** | Container creation times are usually UTC. `takenAtSource = video-meta`; the local time is derived from the GPS-inferred or user-set offset when known, else shown as UTC with a "Date may be off by your timezone" note and the same "Fix date" action. |
| **Wrong camera clock or timezone** | Select photos → "Adjust date and time": shift by ±hours/days, or set an exact time for one photo and shift the rest by the same delta. The preview shows before → after for the first and last photo. Sets `takenAtSource = user`; the EXIF value stays in `Metadata` and "Reset to original" restores it. |
| **Dates in the future or before 1990** | Kept as written, but counted under "Date uncertain" and flagged in the upload summary. |
| **Burst of photos with identical timestamps** | Order by sub-second EXIF if present, then file name. |
| **No GPS** | Counted under Place › "No location". Day headers omit the place. The map shows a "1,204 photos have no location" pill linking to that filter with "Add location" ([07](./07-map-and-places.md#6-photos-without-location)). |
| **Filter returns nothing** | "No photos match these filters." Lists the chips and suggests removing the one whose removal yields the most results ("Remove Place: Goa to see 1,902 photos"). |
| **Search returns nothing before indexing finishes** | "Still indexing 3,200 of 10,000 photos. Results may be incomplete." shown above results. |
| **Item still processing** | A tile with the file-type icon, name and "Processing"; it becomes a normal tile when the thumbnail event arrives. A failed item shows "Could not read this file" with Retry and Download. |
| **RAW that cannot be decoded** | Placeholder tile with the format name; the original is stored and downloadable. Counted under a "Needs attention" entry in More. |
| **Empty library** | The existing empty state (`src/App.tsx:33`) plus a drop target and "Choose folder". |
| **Person or place in URL no longer exists** | Chip shown as "Unknown person" with a remove button; the rest of the filter applies. |
| **Facet has more than 1,000 values** (tags, places) | The popover shows the top 50 by count and a search field that queries the server; the list is virtualized. |
| **Server unreachable** | The current view stays on screen with a banner "Cannot reach your server. Retrying…". Thumbnails already in the browser cache still show; actions that write are disabled until the connection returns. |
| **Session expired** | A sign-in dialog opens over the current view and returns to the same URL afterwards. |

## 9. Keyboard model

Focus lands on three regions in order: top bar, filter bar (which contains the view switcher), content. `F6` cycles regions. Timeline and bento are a single tab stop (roving tabindex, `role="grid"`, each group a `rowgroup` labelled by its header). The list view is a single tab stop with cell navigation.

### Global

| Key | Action |
|---|---|
| `/` or `Ctrl/⌘`+`K` | Focus search |
| `F` | Open the filter bar (focus first facet) |
| `G` then `P` / `A` / `M` / `E` / `L` / `R` | Go to Photos / Albums / Map / People / Places / Graph |
| `G` then `D` | Jump to date (opens a small date input) |
| `V` then `T` / `L` / `B` | View as timeline / list / bento |
| `1` / `2` / `3` | Group by day / month / year |
| `U` | Open the upload dialog |
| `?` | Show the shortcut list |
| `Ctrl/⌘`+`Z` | Undo last trash, tag or album action (while its toast is visible) |

### Timeline and bento

| Key | Action |
|---|---|
| `←` `→` `↑` `↓` | Move focus by one tile; up/down keep the nearest horizontal position across rows of different layouts |
| `Home` / `End` | First / last tile in the row |
| `Ctrl/⌘`+`Home` / `End` | First / last item |
| `PageUp` / `PageDown` | Move by one viewport |
| `Alt`+`↑` / `↓` | Previous / next group header |
| `Enter` | Open the viewer |
| `Space` or `X` | Toggle selection |
| `Shift`+arrows | Extend selection |
| `Shift`+click | Select range from the last focused tile |
| `Ctrl/⌘`+`A` | Select all in the current filter (confirmation above 1,000) |
| `Esc` | Clear selection |
| `S` | Toggle favorite on focused or selected |
| `A` | Add to album |
| `T` | Add tag |
| `L` | Set location |
| `Delete` / `Backspace` | Move to Trash (with Undo toast) |
| `I` | Toggle info panel |

### List view

| Key | Action |
|---|---|
| `↑` / `↓` | Previous / next row |
| `←` / `→` | Previous / next cell in the row |
| `Enter` on a row | Open the viewer |
| `Enter` on a header | Sort by that column; again to reverse |
| `Alt`+`←` / `→` on a header | Narrow / widen the column |
| `Space`, `Shift`+`↑`/`↓`, `Ctrl/⌘`+`A`, `S`, `A`, `T`, `L`, `Delete` | Same as the timeline |

### Viewer

| Key | Action |
|---|---|
| `←` / `→` | Previous / next in the current order (seek when a video has focus) |
| `Esc` | Close; focus returns to where it came from |
| `S`, `A`, `T`, `L`, `I`, `Delete` | Same as the grid, on the open item |
| `+` / `-` / `0` | Zoom in / out / fit |
| `Space` or `K`, `M`, `F` | Video: play or pause, mute, fullscreen |
| `Shift`+`S` | Share |
| `D` | Download |

### Filter bar and popovers

| Key | Action |
|---|---|
| `←` / `→` | Move between facet buttons and view options (`role="toolbar"`) |
| `Enter` / `↓` | Open the popover |
| Typing | Filters the value list in searchable facets |
| `Space` | Toggle the focused value |
| `Esc` | Close the popover, focus returns to its button |
| `Backspace` on an empty search box | Remove the last chip |

Single-letter shortcuts are disabled while a text input has focus and can be turned off in Settings (WCAG 2.1.4). Every shortcut has a visible control that does the same thing.

## 10. Acceptance tests for this spec

1. With the 100k synthetic library, scrolling from top to bottom by scrubber drag keeps p95 frame time ≤ 16.7 ms in timeline and bento views (Playwright trace), on Chromium, Firefox and WebKit.
2. Toggling any facet at 100k updates the view and counts within 250 ms p95 on the reference setup.
3. For 200 randomly generated filter combinations, the count shown on a facet value equals the result count after selecting it.
4. Reloading any of 20 recorded URLs, in a second browser signed in to the same library, reproduces the same first visible item, the same view and the same chips.
5. The parser's table of 60 example queries produces the expected chips.
6. All actions in section 9 work without a pointer; axe-core reports no serious or critical violations on `/photos` in each of the three views, with a popover open, and with the viewer open.
7. A library of fixtures (no EXIF, EXIF without timezone, future date, identical timestamps, no GPS, a video, a RAW + JPEG pair, an undecodable RAW) produces the groupings, badges and labels in section 8.
8. Switching timeline → list → bento → timeline keeps the anchored item at the top and the selection intact.
9. The bento layout for a fixed set of 500 fixtures is byte-identical across two runs and across the three browser engines at the same width.
10. The viewer traps focus, restores it on close, plays a video with seeking, and steps through the filtered order from each of the three views (component and end-to-end tests).
11. The list view announces sort changes, exposes `aria-rowcount` equal to the result count, and all columns are reachable by keyboard.
