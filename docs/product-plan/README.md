# OpenPhotos product plan

Status: revised 2026-12-20 to match the owner's decisions in [11-decisions.md](./11-decisions.md). Written against commit `04f4b47` (version 0.1.0).

## Vision

OpenPhotos is an open-source (AGPL-3.0), self-hosted photo library. A person or household runs the OpenPhotos server with `docker compose`, connects a storage bucket they own (AWS S3, Google Cloud Storage, or another S3-compatible store), and uploads photos, RAW files and videos from any modern browser, including Safari on iOS. The server encrypts every file before it reaches the storage provider and holds the keys itself; this is encryption at rest, not end-to-end encryption. The library then sorts itself: a timeline by day, month and year, a list view and a bento grid, a map of every geotagged photo, automatic tags and natural-language search, people grouped by face as an experimental opt-in, and a graph that connects photos by date, place and people. All machine learning runs on the user's server. The browser talks to that server and nothing else. There is no service run by the project, and everything can be exported in open formats or recovered from the bucket with the master key.

## How to read this set

Read `01` to learn what exists, `11` for what the owner decided, `02` for what we are building and for whom, `08` for the order of work. The rest are specs you open when you work on that area.

| File | What it answers |
|---|---|
| [01-current-state.md](./01-current-state.md) | What is completed, what is broken or misleading, what is not started. Evidence by file and line. |
| [02-product-requirements.md](./02-product-requirements.md) | PRD: users, principles, user stories with acceptance criteria, non-functional requirements, metrics, non-goals. |
| [03-architecture.md](./03-architecture.md) | Web client, self-hosted server and the user's bucket: storage adapters, encryption and keys, signed URLs versus streaming, auth, data model, upload and job pipeline, deployment, licenses. |
| [04-browse-sort-filter.md](./04-browse-sort-filter.md) | View switcher, timeline, list view, bento grid, modal viewer, sorting, faceted filters, URL state, query parsing, keyboard model. |
| [05-classification-and-search.md](./05-classification-and-search.md) | Auto-tagging and semantic search on the server: models, taxonomy, thresholds, evaluation on public datasets. |
| [06-faces-and-people.md](./06-faces-and-people.md) | Face pipeline, People UI, the experimental opt-in, deletion, operator responsibilities. |
| [07-map-and-places.md](./07-map-and-places.md) | Map view, tiles served by the server, reverse geocoding, place pages, location privacy. |
| [08-roadmap.md](./08-roadmap.md) | Phases, exit criteria, effort, schedule, first two weeks of PRs. |
| [09-risks-and-open-questions.md](./09-risks-and-open-questions.md) | Risk register, questions resolved by the owner, questions still open, facts to verify. |
| [10-backlog.md](./10-backlog.md) | 70 issue-ready backlog items grouped by phase. |
| [11-decisions.md](./11-decisions.md) | Owner decisions of 2026-12-20. The source of truth where anything else disagrees. |
| [12-graph-view.md](./12-graph-view.md) | Graph view: nodes, edges, summarisation, interaction, rendering library, endpoints, accessibility fallback. |
| [smart-search-costs.md](./smart-search-costs.md) | Decision paper: what smart search, tags and people would cost on Cloudflare, their model licences and privacy, and the smallest first version. |

## Terminology

| Term | Meaning |
|---|---|
| Web client | The React app in the browser. It holds no library data of its own. |
| Server | The self-hosted OpenPhotos server: API, worker and Postgres, run with `docker compose`. Required. |
| Bucket | The user's own object storage (AWS S3, Google Cloud Storage, or S3-compatible) where encrypted originals and derived files live. |
| Operator / owner | The person who runs the server, owns the bucket and holds the master key. In the app their role is "owner". |
| Member | Someone invited to a server, with their own private library. |
| Upload | Sending photos or videos from the browser to the bucket through the server. |
| Import | Bringing in a folder tree or an export archive together with its metadata (an OpenPhotos export in v1.0; other services' archives later). It runs through the same upload path. |
| Encrypted at rest | Files are encrypted by the server before they reach the bucket, and the server holds the keys. Never called end-to-end encryption. |
| Master key | The key on the server host that unlocks everything. Losing it loses the library. |
| Asset | One uploaded file as stored in the data model. The UI says "photo", "video" or "item". |
| Derived file | A thumbnail, preview, video proxy or face crop made from an original. |
| Tag | A label on an asset, either suggested by a model or added by the user. |
| Person | A named or unnamed group of faces. Requires the experimental face grouping to be switched on. |
| Place | A city-level location derived from GPS coordinates by the server's gazetteer. |
| Event | A run of photos close together in time and place; a node type in the graph view. |
| Facet | One dimension you can filter by (date, place, person, camera, type, tag, album, favorite). |
| View | One way of showing the filtered set: timeline, list, bento, map or graph. |

The earlier terms "Tier A" (browser-only app) and "Tier B" (optional server) are retired. There is one architecture.

## Status snapshot

Status values: **Done** (works as a user would expect), **Partial** (some of it works), **Broken** (present but misleading or failing), **Not started**. Status describes the code at commit `04f4b47`; the last column is the phase in [08](./08-roadmap.md) that delivers or fixes it.

| Area | Status | Note | Planned phase |
|---|---|---|---|
| Upload multiple image files | Partial | File picker only; wrong count in toast; no drag-and-drop or folders; nothing is actually uploaded yet | 0 (fixes), 2 |
| Persistence | Broken | Base64 in `localStorage`; fails after a handful of phone photos, no error handling | 0 (guard), 2 (server and bucket) |
| Thumbnails | Not started | Grid renders full originals | 2 |
| Grid layout | Done | CSS-column masonry, 2 to 5 columns. Replaced by the justified timeline, list and bento views | 3 |
| Search by name | Partial | Substring match on file name and album name only | 3 (filters), 5 (semantic) |
| Favorites | Done | One display bug in the viewer | 0 |
| Multi-select and bulk remove | Partial | Works, but remove is a permanent delete | 2 (trash), 3 (keyboard selection) |
| Albums | Broken | One hardcoded album "Imports"; album view shows every photo | 0 (interim), 3 |
| Viewer (lightbox) | Partial | Opens and closes by click; no Esc, arrows, focus trap | 0 (baseline), 3 (full modal viewer) |
| Share | Broken | Shares or copies a base64 data URL | 0 (file share), 8 (links) |
| Trash / undo | Not started | | 2 |
| Storage meter | Broken | Computed as `photos × 4%` | 2 |
| Server, accounts, passkeys | Not started | | 1 |
| Storage adapters (S3-compatible, GCS) | Not started | | 1 |
| Encryption at rest, key management, backups | Not started | | 1 |
| Multi-device sync | Not started | Follows from the server being the source of truth | 2 |
| EXIF (date, GPS, camera, orientation) | Not started | Date shown is file modified time | 2 |
| HEIC | Not started | | 2 |
| RAW | Not started | | 2 |
| Video | Not started | | 2 |
| Duplicate detection | Not started | | 2 (exact), 8 (near) |
| Timeline grouping (day/month/year) | Not started | | 3 |
| Sorting controls | Not started | | 3 |
| Faceted filtering and URL state | Not started | | 3 |
| List view, bento grid, view switcher | Not started | | 3 |
| Map and places | Not started | | 4 |
| Auto-tagging (classification) | Not started | Server-side | 5 |
| Natural-language search | Not started | Server-side | 5 |
| Face detection, people | Not started | Experimental opt-in, off by default, no legal review | 6 |
| Graph view | Not started | | 7 |
| Share albums by email (account required) | In progress | Public links dropped (11 Q20) | First milestone |
| Export and import of an export | Built | People and tags follow when they exist (OP-064) | 8 |
| Recover a library from bucket and key | Not started | | 8 |
| Installable app shell | Not started | Browsing needs the server; there is no offline mode | 8 |
| End-to-end encryption | Not planned for v1.0 | A possible later mode; would disable server ML | later |
| Safari and iOS | Not verified | Full support is required | 0 onward (test matrix), 3 (conformance pass) |
| Accessibility | Partial | Focus styles and reduced motion exist; viewer and grid keyboard model missing | 0, 3, 7 |
| Privacy (no third-party requests) | Broken | Google Fonts is loaded on every page view | 0 |
| i18n | Not started | | 0 (scaffold) |
| Tests | Not started | CI runs lint and build only | 0 |
| Repo hygiene (CI, templates, policies, DCO) | Partial | LICENSE is a stub that links to the AGPL text | 0 |

In one line: the visual shell and the basic interactions exist; there is no server, no storage, no encryption and no upload yet, and every feature the owner asked for (classification, faces, map, sorting by date/month/location/people, the graph) is not started. v1.0 is estimated at 51 person-weeks ([08](./08-roadmap.md)).
