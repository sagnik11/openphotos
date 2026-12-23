# 12. Graph view

Back to [index](./README.md). Related: [04 Browse, sort, filter](./04-browse-sort-filter.md), [06 Faces and people](./06-faces-and-people.md), [07 Map and places](./07-map-and-places.md), [08 Roadmap](./08-roadmap.md).

This is the spec for the view the owner added in [11 Q17](./11-decisions.md): a graph showing photos connected by date, location and people. Built in Phase 7 ([08](./08-roadmap.md)), after the map (places) and faces (people) exist.

**Paused** (2026-12-23): without places or people in the library there is nothing to connect. Why, and what would make it worthwhile: [OP-058](./10-backlog.md#phase-7-graph-view-v09).

## 1. Purpose and principles

The timeline answers "when", the map answers "where", People answers "who". The graph answers "how do these relate": who appears with whom, who was where, which trips shared the same people.

1. **A graph of things, not of photos.** A library of 100,000 photos drawn as 100,000 nodes is unreadable and unrenderable. The default graph shows people, places and events. Photos appear only when the user expands something.
2. **Every node and every edge is a filter.** A node is one facet value. An edge is the intersection of two. Anything on screen can be opened as an ordinary filtered view, so the graph is a way into the library and never a dead end.
3. **Same filter state as every other view.** `/graph` takes the query string defined in [04 section 6](./04-browse-sort-filter.md#6-url-state). The chip row and the view switcher are the same components.
4. **Stable.** The same library and the same filter produce the same picture. Nodes do not jump around between visits.
5. **Not the only way.** Everything the graph shows is also available as a table ([section 9](#9-accessibility-fallback)).

## 2. Nodes

### 2.1 Node types

| Type | Is | Facet it maps to | Shown by default | Size encodes | Appearance |
|---|---|---|---|---|---|
| **Person** | A named or unnamed `Person` that is not hidden | `person=<id>` | Yes, when face grouping is on for the library | Photo count (area, square-root scale) | Circle with the cover face |
| **Place** | A city-level `Place`; aggregated to region or country when zoomed out or when the node budget is tight | `place=<id>` | Yes | Photo count | Rounded square with a pin glyph and name |
| **Event** | An `Event` (section 2.2) | `from`/`to` plus the event's place | Yes when the time window is two years or shorter; otherwise collapsed into year nodes | Photo count | Hexagon with a cover photo and a date label |
| **Year / month** | A time bucket that stands in for many events | `y=` or `m=` | When events are collapsed | Photo count | Small labelled pill |
| **Photo** | One asset | `open=<id>` | Never in the overview; only inside an expansion | Fixed | 40 px rounded thumbnail |
| **Tag** | An accepted or high-confidence tag | `tag=<key>` | No. A toggle adds the top tags. | Photo count | Outlined chip |

Shape, glyph and label distinguish types; color is an additional cue taken from the existing palette and is never the only one.

Without face grouping the graph has no person nodes and shows places, events and optionally tags. A line under the toolbar says "People are not shown because face grouping is off" with a link to the explanation page ([06 section 5](./06-faces-and-people.md#5-experimental-opt-in)). The graph must be useful in that state, since faces are experimental and off by default.

### 2.2 Events

An event is a run of photos close together in time and space. It is the "date" dimension of the graph in a form a person recognizes: "Sat 14 Dec 2024 · Palolem", not a calendar cell.

| Rule | Value |
|---|---|
| Order | Assets sorted by `takenAtLocal` |
| Start a new event when | the gap to the previous asset exceeds 6 hours, or both assets have GPS and are more than 50 km apart |
| Merge consecutive events when | they are on consecutive days, share the same place, and that place is more than 50 km from the user's most frequent place. This turns a week away into one event. |
| Minimum size | 5 assets. Smaller runs get no event and attach to their day's month node. |
| Title | Generated: date or date range, plus the dominant place. The user can rename it. |
| Excluded | Assets with `takenAtSource = file-mtime` and assets typed Screenshot or Document |
| Storage | `Event` rows and `Asset.eventId`, computed by the `event` stage ([03 section 9.2](./03-architecture.md#92-stages)) and recomputed for the affected time span when dates or locations are edited |

The thresholds are starting values to tune on the synthetic library and the maintainers' own libraries.

## 3. Edges

### 3.1 Edge rules

| Edge | Exists when | Weight (`count`) | Opens as |
|---|---|---|---|
| Person – Person | Two people appear in the same photo | Photos containing both | `person=a,b&pm=all` |
| Person – Place | A person appears in photos at a place | Photos | `person=a&place=p` |
| Person – Event | A person appears in an event's photos | Photos | `person=a` + the event's date range |
| Place – Event | An event has photos at a place | Photos | `place=p` + date range |
| Event – Event (sequence) | Consecutive events in time, shown only in the time-axis layout | Fixed, weak | Not clickable |
| Tag – Person / Place / Event | Tag nodes are on, and the tag appears in their photos | Photos | `tag=t` + the other node's filter |
| Photo – anything | The photo node is shown inside an expansion | 1 | The viewer |

Place – Place and Person – Person through "same event" are deliberately absent: they connect almost everything to everything and add no information the edges above do not already show.

### 3.2 Strength and thresholds

Raw counts make the most photographed person the hub of everything. Two numbers are kept per edge:

- `count`: photos in common. Shown in tooltips and the table. Drives edge thickness on a log scale: `1 + 2·log10(count)` px, capped at 8 px.
- `strength`: `count / sqrt(n_a × n_b)`, where `n` is each endpoint's photo count under the current filter (the Ochiai coefficient, between 0 and 1). Used to rank and prune, and for the layout's attraction.

Pruning, applied on the server in this order:

1. Drop edges with `count` below 3 (2 for libraries under 2,000 photos).
2. For each node keep its 8 strongest edges by `strength`; an edge survives if either endpoint keeps it.
3. Drop nodes left with no edges, except the focused node.

The toolbar has a "Detail" slider with three stops that maps to (minimum count, edges per node): (5, 5), (3, 8), (2, 12).

### 3.3 Where the numbers come from

`GraphEdge` holds unfiltered aggregates per library (`aType`, `aId`, `bType`, `bId`, `count`, `firstAt`, `lastAt`). The `graph` stage updates it incrementally when faces are assigned, places change or events are recomputed. The unfiltered overview reads this table directly.

With filters or a time window active, the server computes aggregates on the fly from `Asset`, `Face` and `Event` under the same SQL predicate the facet engine uses ([04 section 5.3](./04-browse-sort-filter.md#53-index-and-performance)). That is a few grouped queries over at most the filtered assets.

## 4. Summarising large graphs

Three levels. The user moves between them by focusing and expanding; the server never returns more than a level's budget.

| Level | Shows | Budget | Reached by |
|---|---|---|---|
| **Overview** | The top entities of each enabled type by photo count under the current filter. Events collapse into year nodes when the window is longer than two years, and places collapse into regions or countries when there are more places than the budget allows. | 150 nodes, 600 edges | Opening `/graph` |
| **Focus** | One node, its strongest neighbours of each type (up to 25 per type, "Show more" adds 25), and the edges among those neighbours | 120 nodes, 500 edges | Selecting a node |
| **Photos** | The photos behind one event node or one edge, as photo nodes around it, most recent first, with a stub node "+412 more" that opens the filtered timeline | 60 photo nodes | Expanding an event or an edge |

Other reductions:

- **Time window.** A two-handle range slider with a per-month histogram, the same control as on the map ([07 section 2.4](./07-map-and-places.md#24-time-filter-on-the-map)). It writes `from`/`to`. Narrowing the window is the main way to make a big library legible.
- **Type toggles.** People, Places, Events, Tags. At least one must stay on.
- **Remainder nodes.** When entities are cut by the budget, one muted node per type reads "37 more places" and opens the Connections table filtered to that type. Nothing is hidden without a visible sign.
- **Communities (P1).** Louvain community detection (`graphology-communities-louvain`, MIT; verify) can group the overview into clusters, each drawn with a hull and labelled with the names of its two largest nodes. No descriptive names are generated. Not required for v1.0.

Hard limits are in [section 8](#8-performance-limits).

## 5. Interaction

### 5.1 Layout of the screen

```
┌──────────────┬───────────────────────────────────────────────────────────────────┬───────────────┐
│ sidebar      │ [ Search…                              ] [Filters (1)] [+ Upload]  │ Priya         │
│              ├───────────────────────────────────────────────────────────────────┤ 1,204 photos  │
│              │ (Year: 2024 ✕)        [Timeline|List|Bento|Map|Graph]              │ 2016 – 2026   │
│              │ [☑ People ☑ Places ☑ Events ☐ Tags]  Detail ▁▃▅  [Graph | Table]   │               │
│              ├───────────────────────────────────────────────────────────────────┤ Strongest     │
│              │                                                                   │ connections   │
│              │        (Mom)━━━━━━(Priya)══════[Palolem]                          │ Mom      412  │
│              │           ╲         ║    ╲        │                               │ Palolem  388  │
│              │            ╲        ║     ⬡ 14–19 Dec 2024                        │ Arjun    301  │
│              │         [Pune]    (Arjun)          ╲                              │ Pune     290  │
│              │                      ╲            [Agonda]                        │ …             │
│              │                       ⬡ Diwali 2024         ( 37 more places )    │               │
│              │                                                                   │ [Open photos] │
│              │                                             [+] [−] [◎ Fit]       │ [Expand]      │
│              ├───────────────────────────────────────────────────────────────────┤ [Show on map] │
│              │ 2015 ▁▂▁▃▇▅▂▁▁▂▃█▆▂▁ 2026        [◀ Jan 2024 ━━━━━━ Dec 2024 ▶]   │               │
└──────────────┴───────────────────────────────────────────────────────────────────┴───────────────┘
```

### 5.2 Actions

| Action | Pointer | Keyboard | Result |
|---|---|---|---|
| Inspect | Hover | Move focus to the node | Tooltip: name, type, photo count, date range. The node's edges and neighbours are emphasized; the rest dims. |
| Select | Click | `Enter` | Side panel shows the node with its strongest connections and actions. The URL gains `focus=<type>:<id>`. |
| Focus | Double-click, or "Focus" in the panel | `F` | Switches to the Focus level centred on the node. Back returns to the previous graph. |
| Expand neighbours | "Show more" in the panel | `E` | Adds the next 25 neighbours of each type |
| Expand to photos | Click an event node's badge or an edge; "Expand" in the panel | `X` | Photos level for that event or edge |
| Open as photos | "Open photos" in the panel, or `Alt`+click | `O` | Navigates to the timeline with the node's or edge's filter added |
| Open the viewer | Click a photo node | `Enter` on a photo node | Modal viewer over the graph ([04 section 3.5](./04-browse-sort-filter.md#35-modal-viewer)); previous/next step through that expansion's list |
| Add as a filter | "Filter by this" in the panel | `Shift`+`Enter` | Adds the node's facet chip and reloads the graph under it |
| Filter by facet | Filter bar, chips, time slider, type toggles | Same as [04](./04-browse-sort-filter.md#9-keyboard-model) | The graph is recomputed for the filtered set |
| Pin a node | Drag it | `P`, then arrow keys to move | The node keeps its position for this session |
| Pan and zoom | Drag background, wheel, pinch | Arrow keys, `+` / `-`, `0` to fit | |
| Select an edge | Click it | `Tab` from a selected node cycles its edges | Panel shows both ends, the count, the date range, "Open photos", "Expand" |
| Show elsewhere | "Show on map", "Show in graph" | | A place node opens `/map` at its bounds; person, place and photo pages have "Show in graph", which opens `/graph?focus=…` |
| Rename an event | Edit in the panel | `F2` | Sets `Event.title` |

The graph never mutates the library except for renaming an event. Merging people, setting locations and tagging happen in their own screens.

URL parameters added by this view: `focus=<type>:<id>`, `expand=<type>:<id>` or `expand=<type>:<id>~<type>:<id>` for an edge, `types=person,place,event,tag`, `detail=1|2|3`, `tab=table`. Camera position is not in the URL.

## 6. Layout and rendering

### 6.1 Library choice

| | sigma.js + graphology (chosen) | cytoscape.js |
|---|---|---|
| Renderer | WebGL | Canvas 2D |
| Comfortable size | Thousands of nodes and edges at 60 fps | Hundreds to low thousands before frame time suffers |
| Data model | `graphology`, a separate, well-tested graph library with algorithms (layouts, communities, metrics) as packages | Built in |
| Layout | `graphology-layout-forceatlas2`, with a Web Worker build; also noverlap and circular | Many built-in and extension layouts (cose, fcose, dagre) |
| Images in nodes | Through the `@sigma/node-image` program | Built in |
| Styling | Programmatic reducers; custom node programs for shapes | Stylesheet-like, richer out of the box |
| Compound nodes, edge bundling | Not built in | Built in |
| License | MIT | MIT |

**Decision: sigma.js v3 with graphology.** The node budgets here are modest, but the photo-expansion level puts dozens of image nodes on screen at once on phones, and WebGL keeps pan and zoom smooth where Canvas 2D would not. Graphology also gives the pruning, community and metric code a tested home that runs equally in a worker. The cost is that square and hexagon node shapes and the hull for communities need small custom rendering code, which cytoscape.js would provide ready-made.

Verify before adopting: the current major version and maintenance status of sigma.js and of `@sigma/node-image`; that image textures from same-origin authenticated URLs load correctly (cookies are sent; no CORS mode problem); WebGL context limits on iOS Safari when the map has also been opened in the same session; bundle size (target ≤ 150 kB gzip for the route). Cytoscape.js is the fallback if any of these fail.

### 6.2 Layout

| Aspect | Spec |
|---|---|
| Algorithm | ForceAtlas2 in a Web Worker, with `strength` as edge weight, gravity scaled to node count, and a node-overlap pass (noverlap) at the end so labels and thumbnails do not collide |
| Determinism | Initial positions are seeded from a hash of each node id. The layout runs a fixed number of iterations (300 for the overview) and stops. The same input gives the same picture. |
| Continuity | When the graph changes (filter, expand), nodes that persist start from their current positions and new nodes start next to the neighbour they were expanded from. Positions animate over 300 ms. |
| Reduced motion | No animation: the layout is computed off-screen and shown in its final state. |
| Position cache | Final positions for the unfiltered overview are stored per library revision in the browser's session storage, so returning to the graph is instant and unchanged. |
| Time-axis mode (P1) | A toggle that pins event and year nodes to a horizontal time axis and lets people and places float above and below under the same forces. Sequence edges are drawn in this mode only. |
| Labels | Always shown for the focused node, its neighbours, and the largest nodes that fit without overlap; others on hover or focus. Text uses Manrope and the app's text color on a translucent plate for contrast (4.5:1). |
| Thumbnails | Cover faces and event covers use the 256 px thumbnail endpoint. Requests are capped at 8 in flight; nodes show their dominant color until loaded. |
| Theme | Light and dark, from the existing tokens. |

## 7. Server endpoints

All are POST with the filter object in the body (the same object the timeline and facet endpoints take), scoped to the caller's library.

| Endpoint | Body | Returns |
|---|---|---|
| `POST /api/graph/overview` | `filter`, `types`, `detail`, `nodeLimit` (≤ 150) | `nodes[]`: `type`, `id`, `label`, `count`, `firstAt`, `lastAt`, `coverAssetId`, `collapsedFrom?`; `edges[]`: `a`, `b`, `count`, `strength`; `remainder`: count of cut entities per type |
| `POST /api/graph/neighbors` | `node`, `filter`, `types`, `limit` (≤ 25 per type), `offset` | Same shape, centred on `node`, including edges among the returned neighbours |
| `POST /api/graph/edge-photos` | `a`, `b?` (omit for a single event), `filter`, `limit` (≤ 60), `cursor` | `assets[]` in the compact index shape, `total` |
| `POST /api/graph/table` | `filter`, `types`, `focus?`, `sort`, `cursor`, `limit` | Rows for the Connections table ([section 9](#9-accessibility-fallback)) |
| `PATCH /api/events/{id}` | `title` | The event |

Rules:

- Node and edge budgets are enforced on the server; a client cannot request an unbounded graph.
- Hidden people never appear in any response. With face grouping off for the library, person nodes and person edges are never computed.
- Responses carry an ETag derived from the library revision and the request body.
- Labels are names the user already sees elsewhere (person names, place names, event titles). Ids, not names, go in URLs.
- The same authorization as every other library endpoint applies; there is no graph across libraries.

## 8. Performance limits

Reference setup as in [02 section 6.2](./02-product-requirements.md#62-performance-budgets).

| Limit or budget | Value |
|---|---|
| Nodes on screen, hard cap | 300 (overview 150 + expansions) |
| Edges on screen, hard cap | 1,200 |
| Image nodes on screen | 100 (60 photo nodes + covers) |
| `overview`, server time, unfiltered, 100k photos / 500 people / 2,000 places / 5,000 events | ≤ 150 ms |
| `overview`, server time, filtered | ≤ 400 ms |
| `neighbors`, server time | ≤ 150 ms |
| Request to stable layout, overview | ≤ 1.0 s at 10k photos, ≤ 2.0 s at 100k |
| Layout worker time, 150 nodes / 600 edges | ≤ 400 ms on the reference laptop, ≤ 1.2 s on the reference phone |
| Pan and zoom frame time | ≤ 16.7 ms p95 on the laptop, ≤ 33 ms p95 on the phone |
| Expand to photos, click to thumbnails visible | ≤ 600 ms |
| Route JS (gzip), lazy | ≤ 150 kB |
| Memory added by the route | ≤ 150 MB |
| `GraphEdge` rows per library | Expected under 200,000 at 100k photos (measure); refresh of one upload batch ≤ 5 s |

If a library exceeds what the aggregate queries can do inside the budget, the response is still bounded: the server lowers `nodeLimit`, sets `remainder`, and the UI shows the remainder nodes. The graph degrades by showing less, never by timing out.

## 9. Accessibility fallback

A force-directed canvas cannot be made fully usable with a screen reader, and for some sighted users a table is simply better. The **Connections table** is a full equivalent, not an afterthought. It is the `Table` side of the `Graph | Table` toggle (`tab=table`) and the default when the browser reports no WebGL.

Overview table (no focus):

| Name | Type | Photos | First – last | Strongest connections |
|---|---|---|---|---|
| Priya | Person | 1,204 | 2016 – 2026 | Mom (412), Palolem (388), Arjun (301) |
| Palolem, Goa | Place | 640 | 2019 – 2024 | Priya (388), 14–19 Dec 2024 (412) |
| 14–19 Dec 2024 · Palolem | Event | 412 | Dec 2024 | Palolem (412), Priya (388) |

Focused table (one node): a heading with the node, then one row per neighbour: name, type, photos in common, strength as a five-step bar with a text equivalent, first – last, and actions "Open photos", "Focus".

| Aspect | Spec |
|---|---|
| Semantics | A real `<table>` with column headers, `aria-sort`, a caption that states the filter and counts ("Connections for Year: 2024. 86 people, places and events."). |
| Parity | Same data, budgets and pruning as the canvas, from `POST /api/graph/table`. Type toggles, detail, time window and filters apply to both. Every action in section 5.2 that changes what is shown has a table equivalent: Focus, Open photos, Filter by this, Show more, Expand (shows the photos as a normal grid below the table). |
| Sorting and paging | Sort by any column; 50 rows per page with "Load more". The remainder is reachable by paging, so the table can show entities the canvas cut. |
| Links | Each connection in the last column is a link that focuses that node. |

The canvas itself is also operable without a pointer:

- It is one tab stop with `role="application"` and a label that states node and edge counts.
- Arrow keys move focus to the nearest node in that direction; `Tab` cycles the focused node's edges; the keys in section 5.2 act on the focused node.
- A visually hidden live region announces focus changes: "Priya, person, 1,204 photos, 14 connections. Strongest: Mom, 412 photos in common."
- A visually hidden list mirrors the nodes on screen, largest first, for screen-reader users who stay in the Graph tab.
- Focus is visible as a ring that meets 3:1 contrast against both the node and the background.
- Edge thickness is never the only carrier of weight: counts are in tooltips, the panel and the table.
- All controls are at least 44 px on touch. Drag to pin has a keyboard equivalent. Pinch zoom has buttons.

## 10. Edge states

| Situation | Behavior |
|---|---|
| Empty library, or a filter with no results | The standard empty state from [04 section 8](./04-browse-sort-filter.md#8-empty-and-edge-states) |
| Fewer than 2 entities, or no edges above the threshold | "Not enough connections to draw a graph yet." with what would help: upload more photos, add locations, lower Detail, widen the time window |
| Face grouping off | Places and events only, with the note in section 2.1 |
| No geotagged photos | People and events only; place nodes absent; a line links to "Add location" |
| Indexing in progress | A banner: "Still processing 3,200 of 10,000 items. The graph will fill in." The graph refreshes on the job-complete event, keeping positions. |
| WebGL unavailable or context lost | Switch to the Table tab with a one-line explanation; offer "Try the graph again" |
| A focused node no longer exists (person merged or deleted) | Follow the merge to the surviving person; otherwise fall back to the overview with a toast |
| Small screens | The side panel is a bottom sheet; type toggles and Detail move into a menu; the time slider stays |

## 11. Acceptance criteria

1. With the 100k synthetic library (500 people, 2,000 places, 5,000 events), `/graph` reaches a stable overview within 2.0 s on the reference setup, with at most 150 nodes and 600 edges, on Chromium, Firefox and WebKit.
2. Loading the same URL twice, and in two browsers, gives identical node positions (compared numerically with a tolerance of 1 px).
3. For 100 randomly chosen edges, the `count` shown equals the result count of the timeline opened with "Open photos" from that edge.
4. For 50 randomly generated filters, every node and edge in the graph response is consistent with the facet counts returned by `POST /api/facets` for the same filter.
5. Hidden people never appear in graph or table responses; with face grouping off there are no person nodes; after "Delete all face data" there are no person rows in `GraphEdge` (automated).
6. Event segmentation on a fixture set with known trips produces the expected events, and editing a photo's date moves it to the right event.
7. Every action in section 5.2 can be performed with the keyboard alone on the canvas, and every one that changes what is shown can be performed in the Table tab.
8. The Table tab passes axe-core with zero serious or critical violations and is read correctly in a manual pass with NVDA + Firefox and VoiceOver + Safari (macOS and iOS).
9. With WebGL disabled the route opens in the Table tab and no error is thrown.
10. Under `prefers-reduced-motion` no layout animation plays.
11. Opening a photo node shows the modal viewer over the graph; closing it returns focus to that node; previous/next step through the expansion's list.
12. No request leaves the app's origin with the graph open (the standard third-party-request test).
13. Frame time while panning the overview at the hard caps (300 nodes, 1,200 edges, 100 image nodes) meets the budgets in section 8.

## 12. Out of scope for v1.0

- Editing the library from the graph (merging people, assigning places, tagging by drawing edges).
- A graph across the libraries of different users on one server.
- 3D or VR layouts.
- Photo-to-photo similarity edges from embeddings ("looks like"). A candidate for later; it would be a separate mode with its own budget.
- Automatic naming of communities or events beyond date and place.
- Saving, exporting or sharing a graph as an image or a link for people without an account.
- Community hulls and the time-axis layout are P1 and may slip past v1.0.
