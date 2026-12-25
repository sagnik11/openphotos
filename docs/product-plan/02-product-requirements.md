# 02. Product requirements

Back to [index](./README.md). Previous: [01 Current state](./01-current-state.md). Next: [03 Architecture](./03-architecture.md).

Revised 2026-12-20 to match the owner's decisions in [11](./11-decisions.md).

## 1. Vision

A photo library that organizes itself as well as the large hosted services do, running on a server the user controls and storing files in a bucket the user owns. The owner's goals, in their words:

- an open-source platform for sharing and uploading photos,
- with "the best level of classifications, face identification",
- that can "show all the images like a map",
- and "the easiest sorting with Date, month, location, people and others".

In product terms: upload to your own storage through your own server ([03](./03-architecture.md)); automatic tags and natural-language search ([05](./05-classification-and-search.md)); people grouped by face, as an experimental opt-in ([06](./06-faces-and-people.md)); a map of the library ([07](./07-map-and-places.md)); a timeline, list and bento grid with one-click filters for every dimension ([04](./04-browse-sort-filter.md)); and a graph that connects photos by date, place and people ([12](./12-graph-view.md)).

"Best level" needs a definition or it cannot be finished. This plan defines it as measurable targets on public benchmark data (section 7 and the evaluation sections of [05](./05-classification-and-search.md) and [06](./06-faces-and-people.md)), with every automatic result presented as a suggestion the user can correct.

## 2. Target users and personas

A server is required, so every library has an operator: the person who runs the server and owns the bucket. That raises the bar to entry compared with the earlier browser-only plan, and the personas reflect it.

| Persona | Situation | Needs | Role |
|---|---|---|---|
| **Dev, the household operator** | Runs a home server or a small VPS with Docker. 120,000 photos, some RAW, a few hundred videos. Has an S3 or GCS account. Tried other self-hosted photo apps. | Setup in under 15 minutes, files in his own bucket that the provider cannot read, server-side indexing, a clear backup story for the key, predictable storage cost. | Owner |
| **Maya, the family archivist** | 40,000 photos across two phones and an old laptop. Not technical. Dev set up the server and sent her an invite. | Upload from any browser including her iPhone, find "grandma at the beach", make an album for a relative, never lose anything. | Member |
| **Lena, the hobby photographer** | 15,000 photos from a mirrorless camera, shot RAW + JPEG. Runs her own instance. | RAW files shown properly, filter by camera and lens, map of trips, fast keyboard culling in a list view, originals untouched. | Owner |
| **Sam, the privacy-sensitive user** | Journalist or activist. Will not use anything that phones home. | No third-party requests from the browser, nothing readable at the storage provider, no face processing unless explicitly enabled, location stripped on share, verifiable open source. | Owner |
| **Contributor** | Developer who finds the repo. | Small reviewable issues, tests, a clear architecture, DCO sign-off instead of a CLA. | n/a |

Dev is the primary persona for setup and administration. Maya is the primary persona for everything after sign-in. When they conflict, Maya's needs decide the default and Dev gets a setting.

## 3. Principles

The first five are the owner's (`README.md:45-51`), with the first reworded as [11](./11-decisions.md) requires. The last three were added by this plan.

1. **Your server, your bucket, your keys.** No project-run service and no account with the project. The browser talks only to the user's server; the server talks only to the user's bucket, plus downloads an owner starts on purpose. Files are encrypted before they reach the storage provider.
2. **Portable.** Originals and metadata export in open formats, the export can be imported again, and the bucket can be decrypted with the master key alone.
3. **Self-hostable.** One `docker compose` file. The code anyone can run is the only code there is.
4. **Understandable.** No dark patterns. The UI says where data is, who can read it, what is automatic, and what is permanent. It never says "end-to-end encrypted".
5. **Accessible.** Core flows work with a keyboard, a screen reader, and a small screen.
6. **Originals are never modified.** Edits to dates, locations and tags are stored as metadata next to the original.
7. **Automatic means suggested.** Tags, people and places from models are suggestions with a visible source. The user's correction always wins and is never overwritten by a re-index.
8. **Honest limits.** When something cannot be guaranteed (a lost master key, an operator who can read members' photos, a shared photo once someone has downloaded it), the UI says so.

## 4. Jobs to be done

| # | When… | I want to… | So that… |
|---|---|---|---|
| J1 | I have photos scattered across devices and folders | upload them to storage I own | I have a single library I control |
| J2 | I remember roughly when something happened | jump to that month or day | I find the photo in seconds |
| J3 | I remember what was in the photo | type a description | I do not need to have tagged anything |
| J4 | I want photos of one person | pick the person | I can make a gift album or just look back |
| J5 | I remember where it was | look at a map | I can browse a trip by place |
| J6 | I want to narrow down | combine date, place, person, camera, type | I get exactly the set I want |
| J7 | I want to show someone | send a link that expires | they can see it without an account |
| J8 | I might leave | export everything | I am not locked in |
| J9 | I have more than one device | see the same library everywhere | I do not manage copies by hand |
| J10 | I am worried about privacy | see what is processed, where it is stored and who holds the keys | I trust the tool |
| J11 | I want to see how things relate | explore who was where, with whom and when | I rediscover photos I would not have searched for |
| J12 | I run the server | know that a disk failure or a bad update will not lose the library | I can recommend it to my family |

## 5. User stories and acceptance criteria

Priorities: **P0** required for v1.0 (Phases 0 to 8), **P1** planned after v1.0 or optional within it, **P2** later. Each story's phase is in [08](./08-roadmap.md).

### 5.1 Library and upload

| ID | Story | Acceptance criteria | Pri |
|---|---|---|---|
| UPL-1 | I can add photos and videos with a file picker, by dragging files or folders onto the window, or by choosing a folder. | All three enter the same upload queue. Dropping onto any view shows a full-window drop target. Nested folders are traversed where the browser allows it; on iOS the picker offers the photo library and Files. | P0 |
| UPL-2 | I see progress and can keep using the app while uploading. | The queue shows uploaded / skipped / failed counts, bytes, speed and time remaining. Browsing stays responsive. Cancel stops new parts within 1 s. | P0 |
| UPL-3 | An interrupted upload resumes. | After a reload or a network drop, reopening the app and re-selecting the same files resumes from the bytes already received; files that finished are not sent again. | P0 |
| UPL-4 | Uploading a file I already have does not create a copy. | Exact duplicates (same SHA-256) are skipped. The summary says "N already in your library". | P0 |
| UPL-5 | The summary is accurate. | The count equals the number of new assets stored. Skipped files are listed with a reason (unsupported type, duplicate, unreadable, too large). | P0 |
| UPL-6 | JPEG, PNG, WebP, GIF, AVIF, TIFF and HEIC/HEIF display correctly. | Each shows a thumbnail and full view in every supported browser. Rotated photos display upright everywhere. | P0 |
| UPL-7 | RAW files are supported. | Common RAW formats ([03 section 9.4](./03-architecture.md#94-decoders)) show a thumbnail and a developed preview. A RAW and a JPEG shot together appear as one item with a "RAW + JPEG" badge. The RAW original downloads byte-identical. An undecodable RAW is stored and shown with a placeholder and a reason. | P0 |
| UPL-8 | Videos are supported. | A video shows a poster frame, duration badge and plays in the viewer with seeking in every supported browser. The original is stored untouched and can be downloaded. | P0 |
| UPL-9 | I can see how much storage the library uses. | Settings and the sidebar show bytes stored in the bucket, split into originals and derived files, plus bucket traffic for the last 30 days. | P0 |
| UPL-10 | I can remove photos safely. | Remove moves to Trash with an Undo toast. Trash lists items with days remaining; items purge after 30 days. Purging deletes the objects from the bucket. "Delete permanently" asks for confirmation. | P0 |
| UPL-11 | I can import a folder or an OpenPhotos export with its metadata. | Sidecar files are read so that albums, favorites, dates, locations and user tags are restored. | P0 |
| UPL-12 | I can review near-duplicates. | A review view groups visually similar photos. Nothing is removed automatically. | P1 |
| UPL-13 | I can import an export archive from another photo service. | The archive's sidecar metadata is mapped to dates, locations and albums. | P2 |

### 5.2 Timeline, views, sorting and filtering

Full spec: [04](./04-browse-sort-filter.md).

| ID | Story | Acceptance criteria | Pri |
|---|---|---|---|
| TL-1 | Photos are grouped by day, with month and year views. | Headers show the date in the user's locale. Grouping uses the capture wall-clock time. Switching day/month/year keeps the same photo at the top of the viewport. | P0 |
| TL-2 | I can jump through time with a scrubber. | Dragging the right-edge scrubber shows year and month labels and lands on that position within 100 ms at 100k photos. | P0 |
| TL-3 | I can sort. | Sort by date taken (newest/oldest), date uploaded, file name, file size, duration. Sort is in the URL. | P0 |
| TL-4 | I can filter by date, month/year, place, person, camera, type, tag, favorite, album, and "no location". | Each facet shows live counts given the other active filters. Several values of one facet combine with OR; different facets combine with AND. | P0 |
| TL-5 | Filters are visible and removable. | Each active filter is a chip with a remove button. "Clear all" resets. The result count updates within the budget in section 6.2. | P0 |
| TL-6 | A filtered view has a URL. | Opening the URL on another device signed in to the same library reproduces the view. Back/forward step through filter changes. | P0 |
| TL-7 | Photos with no capture date are handled openly. | They are placed by file-modified time, labelled "Date from file", and reachable through a "Date uncertain" filter. I can correct the date for one or many. | P0 |
| TL-8 | I can fix a wrong camera clock. | Bulk "shift time by ±N hours/days" and "set timezone" for a selection; `takenAtSource` becomes `user`. | P1 |
| TL-9 | Every view is fully keyboard operable. | Arrow keys move focus, Space selects, Shift+arrows extends, Enter opens. See the keyboard table in [04](./04-browse-sort-filter.md#9-keyboard-model). | P0 |
| VW-1 | I can switch between timeline, list and bento views. | A view switcher changes the layout without changing filters, selection or the first visible photo. The choice is in the URL and remembered per destination. | P0 |
| VW-2 | The list view shows details in columns. | Sortable columns for name, date, type, size, dimensions, duration, place and camera; a column chooser; rows selectable by keyboard. | P0 |
| VW-3 | The bento grid gives a varied overview. | Tiles of four sizes placed by a deterministic rule, so the layout does not change between visits. Works at every breakpoint. | P0 |
| VW-4 | Opening a photo shows it in a modal viewer. | The viewer opens over the current view, traps focus, closes with Esc, steps through the current filtered order, plays video, zooms, and shows an info panel. Its state is in the URL. | P0 |

### 5.3 Classification and smart search

Full spec: [05](./05-classification-and-search.md).

| ID | Story | Acceptance criteria | Pri |
|---|---|---|---|
| CLS-1 | The owner chooses whether the server runs smart search. | Off until an owner switches it on. The switch states what is stored, the model download size and source, and an indexing time estimate for this server. With it off the app is fully usable without tags. | P0 |
| CLS-2 | Photos get tags automatically. | After indexing, photos have tag suggestions from the taxonomy. Precision ≥ 0.80 on the public evaluation set. | P0 |
| CLS-3 | I can tell automatic tags from mine and correct them. | Suggested tags look different from accepted ones. Accept and reject take one action. A rejected tag does not come back for that photo after re-indexing. | P0 |
| CLS-4 | I can search in plain language. | "dog on a beach" returns relevant photos ranked by similarity. Recall@10 on the public retrieval benchmark meets the target in [05](./05-classification-and-search.md#72-metrics-and-targets). Results appear within the budget in 6.2. | P0 |
| CLS-5 | The app shows how it read my query. | "beach 2024 in Goa" becomes chips: `Year: 2024`, `Place: Goa`, `Looks like: beach`. Removing a chip re-runs the search. | P0 |
| CLS-6 | Screenshots and documents are separated. | A "Type" facet offers Photo, Video, Screenshot, Document. Screenshot detection precision ≥ 0.95. | P0 |
| CLS-7 | I can add my own tags. | Typing a new tag on one or many photos creates it. User tags appear in the tag facet and search. | P0 |
| CLS-8 | I can search text inside photos. | OCR text is searchable. | P2 |

### 5.4 People and faces (experimental)

Full spec: [06](./06-faces-and-people.md).

| ID | Story | Acceptance criteria | Pri |
|---|---|---|---|
| PPL-1 | Face grouping is experimental and off until it is turned on. | It sits under Settings › Experimental with a plain warning. No face is detected and no face row exists before it is on. The warning names what is stored, where, and how to delete it. | P0 |
| PPL-2 | Faces are grouped into people. | Cluster purity ≥ 0.90 on the public evaluation set. Groups with fewer than 3 faces go to a "Suggestions" queue instead of the main People grid. | P0 |
| PPL-3 | I can name a person. | Names are user-entered only. Naming takes one click plus typing. The app never guesses a name. | P0 |
| PPL-4 | I can merge, split, and say "not this person". | Merge two people in two clicks. Removing a face from a person records a constraint so it is not re-added. | P0 |
| PPL-5 | I can hide a person. | Hidden people do not appear in People, facets, suggestions or the graph. | P0 |
| PPL-6 | I can delete all face data in one action. | One confirmed action removes every face row, embedding and crop, in Postgres and in the bucket. Verified by test: zero rows and zero objects remain. Turning the feature off offers this deletion. | P0 |
| PPL-7 | I can filter the library by person. | The People facet supports one or several people, with "together" (AND) and "any" (OR). | P0 |
| PPL-8 | An operator can remove the feature from an instance. | With `OPENPHOTOS_FACES=off` the switch, the People pages and the face endpoints are absent. | P0 |

### 5.5 Map and places

Full spec: [07](./07-map-and-places.md).

| ID | Story | Acceptance criteria | Pri |
|---|---|---|---|
| MAP-1 | I can see all geotagged photos on a map. | Clustered markers with counts; clicking a cluster zooms or opens a photo strip. 100k points render within the budget in 6.2. | P0 |
| MAP-2 | The map makes no third-party requests. | Tiles, fonts and sprites come from the user's server. A test asserts zero other hosts. | P0 |
| MAP-3 | The map respects my filters. | The map shows the same filtered set as the timeline. A time-range control on the map narrows by date. | P0 |
| MAP-4 | Places have pages. | Each place page shows its photos, a mini map and the date range. Place names come from data on the server. | P0 |
| MAP-5 | I can add a location to photos that have none. | Select photos, pick a point or search a place name, save. The location is marked as user-set. | P0 |
| MAP-6 | I can see a heatmap. | Toggle between clusters and heatmap. | P1 |
| MAP-7 | An owner can add detailed map tiles. | A regional or planet PMTiles archive can be added from Settings and is served from the bucket through the server. | P0 |

### 5.6 Albums

| ID | Story | Acceptance criteria | Pri |
|---|---|---|---|
| ALB-1 | I can create, rename and delete albums. | Deleting an album never deletes photos; the confirmation says so. | P0 |
| ALB-2 | A photo can be in several albums. | Add to album from the selection bar, the viewer, or by dragging onto the album in the sidebar. | P0 |
| ALB-3 | I can set a cover and reorder. | Cover defaults to the newest photo. Manual order is optional; default is by date. | P1 |
| ALB-4 | I can save a filter as a smart album. | A smart album stores a filter and updates as photos change. | P1 |

### 5.7 Sharing

| ID | Story | Acceptance criteria | Pri |
|---|---|---|---|
| SHR-1 | I can send a photo to another app. | Uses the system share sheet with the image file where supported; otherwise downloads the file. Never puts base64 on the clipboard. | P0 |
| SHR-2 | ~~I can create a public link with expiry, optional password, and revocation.~~ | **Dropped** ([11 Q20](./11-decisions.md)): everyone needs an account to see anything. | – |
| SHR-3 | I choose what metadata leaves. | Share and export dialogs have "Remove location" (default on for sharing) and never include face data unless I opt in. | P0 |
| SHR-4 | I can see and manage what I have shared. | Each album lists who it is shared with (email, role, pending or active) with change-role and remove; removal takes effect immediately. | P0 |
| SHR-5 | I can share an entire album with a person by email address. | An existing account gets it at once under "Shared with me"; an unknown email gets an invite link that only creates an account with that email, and the album appears after sign-in. Roles: viewer (view and download) or contributor (also adds their own photos). Nothing is visible without a signed-in account. | P0 |

### 5.8 Export

| ID | Story | Acceptance criteria | Pri |
|---|---|---|---|
| EXP-1 | I can export everything or a selection. | A ZIP streamed by the server with unmodified, decrypted originals, a JSON sidecar per photo, XMP sidecars, and album manifests. | P0 |
| EXP-2 | An export can be imported again. | Importing an export into an empty library reproduces counts, albums, favorites, dates, locations and user tags. | P0 |
| EXP-3 | Large exports do not exhaust memory. | A 20 GB export completes with flat memory on the server and in the browser, and survives a dropped connection by resuming or by being split into parts. | P0 |
| EXP-4 | The bucket can be recovered without the application database. | A documented command, given bucket credentials and the master key, writes every original to a directory. | P0 |

### 5.9 Server, accounts and storage

Full spec: [03](./03-architecture.md).

| ID | Story | Acceptance criteria | Pri |
|---|---|---|---|
| SRV-1 | I can bring up a server from one file. | `docker compose up` on a clean machine followed by the setup wizard gives a working instance in under 15 minutes, following only the README. | P0 |
| SRV-2 | I can connect my own bucket. | The wizard accepts AWS S3, Google Cloud Storage and a custom S3-compatible endpoint, tests read, write, range and delete, and refuses a publicly readable bucket unless I override. | P0 |
| SRV-3 | Files are encrypted before they reach the provider. | A dump of the bucket contains no plaintext image bytes, file names, dates or coordinates (automated check). The UI says "your server holds the keys" and does not use the phrase "end-to-end". | P0 |
| SRV-4 | I am made to back up the master key. | Setup does not finish until I confirm the recovery kit. The screen says in plain words that losing the key loses the library. | P0 |
| SRV-5 | I can invite the people in my household. | Invite links are single use and expire. Each member has a private library. Members are told that the operator of the server can technically read their photos. | P0 |
| SRV-6 | I can sign in with a password or a passkey. | Both work in every supported browser. I can list and revoke my sessions. | P0 |
| SRV-7 | Changes appear on my other devices. | An edit or upload on one device is visible on another open device within 5 s. Two conflicting edits to one field resolve to the later one and neither device shows stale data after refresh. | P0 |
| SRV-8 | The database is backed up. | A nightly encrypted backup is written to the bucket. A documented restore rebuilds an instance from the bucket and the master key. | P0 |
| SRV-9 | I can rotate the master key and re-key a library. | Rotation completes without touching photo objects. Re-key shows a time and traffic estimate first. | P0 |
| SRV-10 | I can use a GPU. | With the `gpu` profile the worker uses CUDA and the Jobs page shows the provider in use. | P1 |

### 5.10 Graph view

Full spec: [12](./12-graph-view.md).

| ID | Story | Acceptance criteria | Pri |
|---|---|---|---|
| GRF-1 | I can see my library as a graph of people, places and events. | The overview shows at most 150 nodes chosen by photo count, with edges weighted by shared photos. | P0 |
| GRF-2 | I can focus a node and expand its neighbours. | Selecting a node shows its strongest connections; expanding an event or an edge shows its photos. | P0 |
| GRF-3 | The graph respects my filters. | Facet chips and the time window narrow the graph the same way they narrow the timeline. | P0 |
| GRF-4 | Any node or edge opens as photos. | One action opens the timeline or the viewer filtered to that node or pair. | P0 |
| GRF-5 | There is a non-visual equivalent. | A "Connections" table presents the same nodes and edges, sortable and keyboard operable. | P0 |

### 5.11 Settings and privacy

| ID | Story | Acceptance criteria | Pri |
|---|---|---|---|
| SET-1 | One page shows what the server stores and does. | Lists the storage provider and bucket, bytes by class, which features are on and who turned them on, models installed, and the last backup. | P0 |
| SET-2 | An owner can turn each automatic feature on or off. | Separate switches for smart search and for face grouping. Turning one off offers to delete its derived data. | P0 |
| SET-3 | I can delete my library or my account. | "Erase library" removes database rows and bucket objects after confirmation and a prompt to export first, and reports what was deleted. | P0 |
| SET-4 | Signing out can clear this device. | Sign-out offers to clear cached thumbnails from the browser. | P0 |
| SET-5 | The app can be installed. | It installs to the home screen or dock on every supported platform and opens to a clear "cannot reach your server" state when offline. | P1 |

## 6. Non-functional requirements

### 6.1 Privacy and security

- The browser makes zero requests to any origin other than the user's server. Enforced by a `Content-Security-Policy` with `default-src 'self'` and by an end-to-end test on every route.
- The server makes requests only to the configured bucket, plus owner-initiated downloads of model files and map extracts, each of which names the host before starting.
- No analytics, telemetry or crash reporting. If crash reporting is ever added it is opt-in and self-hosted.
- Objects are encrypted before upload to the bucket; keys are held by the server; the limits of that are stated in [03 section 5.1](./03-architecture.md#51-what-it-does-and-does-not-protect).
- Face processing is experimental, off by default, and removable per instance ([06](./06-faces-and-people.md)).
- Shared albums and downloads never include face data.
- argon2id password hashing, passkeys, 128-bit or longer random share tokens stored hashed, rate limits on auth and share endpoints, audit log, non-root containers. A security review is an exit criterion for v1.0 ([08](./08-roadmap.md)).

### 6.2 Performance budgets

Reference client: a 2021 mid-range laptop (4 performance cores, 16 GB RAM, integrated GPU) on current Chrome, and an iPhone 13 on current Safari. Reference server: 4 x86-64 cores, 8 GB RAM, SSD, no GPU, on the same LAN as the client, with the bucket reachable at 100 Mbit/s. Budgets are p95 unless stated and are enforced in CI against a synthetic library ([08](./08-roadmap.md)).

| Metric | 10k items | 100k items |
|---|---|---|
| Cold start to interactive timeline (signed in, warm HTTP cache) | ≤ 1.5 s | ≤ 2.5 s |
| Scroll frame time | ≤ 16.7 ms p95; under 1% of frames over 50 ms | same |
| Scrubber jump to any month | ≤ 100 ms to placeholders | ≤ 100 ms |
| Facet toggle to updated grid and counts | ≤ 120 ms | ≤ 250 ms |
| Viewer open (2048 px preview, cached thumbnail shown first) | ≤ 150 ms to thumbnail, ≤ 600 ms to preview | same |
| Semantic search (text → ranked results) | ≤ 400 ms | ≤ 800 ms |
| Map: fetch, cluster and render all points | ≤ 500 ms | ≤ 1.5 s |
| Graph overview: request to stable layout | ≤ 1.0 s | ≤ 2.0 s |
| Thumbnail request served from the server cache | ≤ 30 ms server time | same |
| Upload-to-visible (12 MP JPEG, after the last byte arrives) | ≤ 2 s | same |
| Ingest throughput (hash, encrypt, metadata, thumbnails; 12 MP JPEG) | ≥ 8 photos/s, network permitting | same |
| Embedding and tagging throughput | ≥ 4 photos/s on CPU (10k in about 45 min); ≥ 30 photos/s with a mid-range GPU | Same rates; 100k is about 7 h on CPU. Resumable. |
| Face detection and embedding | ≥ 6 photos/s on CPU | same |
| Video proxy transcode | ≥ 1× real time for 1080p on the reference server | same |
| Client JS heap while browsing | ≤ 300 MB | ≤ 500 MB |
| Initial JS (gzip), excluding lazy routes | ≤ 220 kB | same |

All server throughput figures are targets to confirm in the Phase 2 and Phase 5 benchmarks.

### 6.3 Accessibility (WCAG 2.2 AA)

- All functionality available from the keyboard (2.1.1); no keyboard trap (2.1.2); visible focus (2.4.7) that is not obscured by sticky bars (2.4.11).
- Timeline and bento use the ARIA `grid` pattern with roving tabindex; the list view is a `grid` with column headers and `aria-sort`; the viewer is a modal `dialog`; the filter bar is a `toolbar` with labelled groups.
- Target size at least 24 × 24 CSS px (2.5.8); this project aims for 44 × 44 on touch.
- Dragging (scrubber, drag-to-album, map pan, graph pan) always has a non-drag alternative (2.5.7).
- Contrast 4.5:1 for text, 3:1 for UI components and focus indicators.
- Status changes (upload progress, result counts) announced through a polite live region, throttled to at most once per 2 s.
- Reduced motion honored, including the graph layout animation. No information conveyed by color alone.
- Photos use the file name or user caption as `alt`; automatic tags are not used as alt text unless the user enables it.
- The map has a list alternative (Places) and the graph has a table alternative (Connections).
- Verified with axe-core on every route in CI (zero serious or critical violations) and a manual screen-reader pass (NVDA + Firefox, VoiceOver + Safari on macOS and iOS) per release.

### 6.4 Availability and durability

- The app needs the server. With no connection it shows a clear state and retries; uploads in progress resume when the connection returns.
- Durability of files is the bucket's. Durability of metadata is the nightly encrypted database backup. Durability of the key is the recovery kit. Settings shows the age of the last backup and warns after 48 hours without one.
- The server never deletes an original except through Trash purge, "Erase library", or duplicate rejection during upload.
- A background check samples stored objects weekly, verifies they exist and decrypt, and reports missing or corrupt objects.

### 6.5 Internationalization

- All strings go through `react-i18next` with ICU plurals from Phase 0. English ships first; community translations are welcome.
- Dates, numbers and relative times use `Intl`. Week start and month names follow the locale.
- Layout uses logical properties (the current CSS already does, for example `inset-inline-start` in `src/App.css:9`), so RTL works without a rewrite.
- Server error messages are returned as codes with parameters and translated in the client.
- Tag taxonomy labels are translatable keys; semantic search is English-only in v1.0 and says so ([05](./05-classification-and-search.md)).

### 6.6 Browser support

All features work in all of these. There is no reduced tier.

| Browser | Versions |
|---|---|
| Chrome and Edge, desktop and Android | Last 2 versions |
| Firefox, desktop and Android | Last 2 versions |
| Safari, macOS and iOS / iPadOS | 17 and later |

Known platform limits that are stated in the UI and are not feature gaps of the app: iOS cannot pick a folder tree from the Photos picker and may hand over converted copies of HEIC files depending on picker settings (verify); iOS suspends uploads while the screen is locked or the browser is in the background, and they go on afterwards; its photo picker hands over only the still picture of a Live Photo (verify); no browser allows uploads to continue after the tab is closed. The test matrix for each release is in [08 section 5](./08-roadmap.md#5-release-and-quality-gates).

### 6.7 Maintainability

- TypeScript strict; oxlint clean. Python typed (pyright or mypy), ruff clean.
- Unit tests for pure logic, component tests for interactive widgets, API tests against a real Postgres, storage conformance tests against MinIO and a GCS emulator (verify emulator fidelity), Playwright for flows on Chromium, Firefox and WebKit.
- Every third-party dependency and data set is listed in `THIRD_PARTY_NOTICES.md` with its license.
- No single source file over about 300 lines.
- Commits carry a DCO `Signed-off-by` line; CI checks it.

## 7. Success metrics

No telemetry exists, so metrics are measured in CI, on public evaluation sets, and by structured user tests.

| Metric | Target for v1.0 |
|---|---|
| Third-party requests from the browser on any route | 0 |
| Clean machine to first uploaded photo, following the README (usability test, 3 operators) | ≤ 15 minutes median |
| Invited member: upload a folder and find a specific photo by month (usability test, 5 people) | ≤ 2 minutes median after upload |
| Plaintext found in a bucket dump | None |
| Auto-tag precision; retrieval recall | Targets in [05 section 7.2](./05-classification-and-search.md#72-metrics-and-targets) |
| Face cluster purity; detection recall | Targets in [06 section 8.2](./06-faces-and-people.md#82-metrics-and-targets) |
| Performance budgets in 6.2 | All pass in CI |
| Export → import round trip; restore from bucket and key | Lossless for the fields listed in EXP-2; restore drill passes |
| axe-core serious/critical violations | 0 |
| Data-loss bugs open at release | 0 |
| Project health: median time to first maintainer response on issues | ≤ 7 days |

## 8. Non-goals for v1.0

- A project-run hosted service or accounts run by the project. A static demo with sample photos is the only thing the project hosts.
- End-to-end encryption. v1.0 is encryption at rest with server-held keys. A mode where keys stay on devices is a possible later addition and would disable server ML and search.
- A browser-only or offline mode. The server is required.
- Photo editing beyond rotate. No filters, crop, or adjustments. No RAW development controls.
- Video editing, adaptive streaming, hardware transcoding, and pairing of Live Photos or motion photos.
- Social features: comments, likes, feeds, public profiles.
- Native mobile apps and background camera-roll backup. The installable web app is the mobile story for v1.0.
- Naming people automatically or matching faces against any external source or across libraries.
- A shared household library (album sharing by email, SHR-5, is in scope).
- Multi-tenant hosting features: quotas, billing, organization management.
- Importing directly from other services' APIs.
- "Memories"-style automatic slideshows. (OCR, P2, is built: [search-and-people, section 10](../design/search-and-people.md#10-text-in-photos).)
