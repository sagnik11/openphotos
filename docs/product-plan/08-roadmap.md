# 08. Roadmap

Back to [index](./README.md). Previous: [07 Map and places](./07-map-and-places.md). Next: [09 Risks and open questions](./09-risks-and-open-questions.md).

Revised 2026-12-20 for the owner's decisions in [11](./11-decisions.md): the server, encryption, bring-your-own storage, RAW, video, three layouts and the graph view are all part of v1.0, and the order of work changes accordingly.

All effort figures are estimates for one experienced full-stack developer working full time. They are planning numbers, not commitments. Issue ids (OP-nnn) refer to [10-backlog.md](./10-backlog.md).

## 1. Phases at a glance

| Phase | Name | Delivers | Effort | Depends on | Release |
|---|---|---|---|---|---|
| 0 | Foundation | Tests, module structure, self-hosted font, license and DCO, router, accessible viewer, i18n scaffold, design tokens | 4 weeks | none | v0.2 |
| 1 | Server core | FastAPI + Postgres, accounts and passkeys, storage adapters (S3-compatible, GCS), envelope encryption, key lifecycle, backups, deployment | 10 weeks | 0 (lightly) | v0.3 |
| 2 | Upload and media pipeline | Resumable encrypted upload, dedupe, metadata, thumbnails, HEIC, RAW, video, media delivery, client moved onto the server, trash | 8 weeks | 1 | v0.4 |
| 3 | Timeline, sorting and layouts | Justified timeline, scrubber, facets and URL state, list view, bento grid, modal viewer, albums, keyboard model | 8 weeks | 2 | v0.5 |
| 4 | Map and places | Tile serving, clustered map, heatmap, places, set-location | 3 weeks | 3 | v0.6 |
| 5 | Tagging and search | Model registry, embeddings in pgvector, auto-tags, query parser, semantic search, public-data evaluation | 4 weeks | 2 (UI parts need 3) | v0.7 |
| 6 | Faces (experimental) | Opt-in switch and warning, detection, clustering, People UI, one-action deletion, operator note | 4 weeks | 5 | v0.8 |
| 7 | Graph view | Events, graph aggregates and endpoints, canvas, interaction, connections table | 4 weeks | 3, 4, 6 | v0.9 |
| 8 | Sharing, export and polish | Metadata stripping, export and re-import, bucket recovery tool, re-key, smart albums, near-duplicates, security review, release hardening | 6 weeks | 3 | **v1.0** |

**v1.0 is 51 person-weeks.** Plan on 61 with a 20% allowance for review, releases and the unknowns listed below.

How the numbers were made: each phase is the sum of its backlog items at S = 0.5 day, M = 2.5 days, L = 6 days, rounded to the nearest week.

Compared with the earlier plan: browser-only v1.0 was put at 24 person-weeks and the optional server at a further 10, so the comparable old figure is 34. The growth from 34 to 51 is roughly: storage adapters for two provider families, envelope encryption, key lifecycle and backups (+6); RAW and video (+3); list view, bento grid and a fuller viewer (+3); the graph view (+4); and a foundation phase estimated from its own backlog (+1). Server-side ML is simpler than the browser ML it replaces and the browser storage layer is gone; both are already netted into those figures.

Where the estimate is weakest: Phase 1 (encryption format and review, provider differences between S3-compatible stores), Phase 2 (RAW and video edge cases are open-ended), and Phase 7 (a new kind of screen with no prior art in the codebase).

After v1.0, unscheduled: a mode where keys stay on the user's devices (OP-069 is its design document), OCR (OP-070), import from other services' export archives, shared albums between members, hardware video transcoding, API tokens and OIDC.

## 2. Critical path and schedule

With one developer everything is sequential in phase order. With two, the foundation block (Phases 0 to 2, 22 person-weeks) is split so that the server core and the client foundation proceed together, and after that two tracks run side by side.

```mermaid
gantt
  title OpenPhotos roadmap to v1.0 with two developers (estimates, start Monday 2026-12-21)
  dateFormat YYYY-MM-DD
  axisFormat %b %Y

  section Track A (critical path)
  P1 Server core (auth, storage, encryption)      :crit, p1, 2026-12-21, 10w
  P2 Finish upload, delivery, client switch       :crit, p2b, after p1 p2a, 1w
  P3 Timeline, sorting, layouts                   :crit, p3, after p2b, 8w
  P4 Map and places                               :crit, p4, after p3, 3w
  P7 Graph view                                   :crit, p7, after p4 p6, 4w

  section Track B
  P0 Foundation                                   :p0, 2026-12-21, 4w
  P2 Media pipeline (metadata, RAW, video)        :p2a, after p0, 6w
  P2 Finish (joint)                               :p2c, after p1 p2a, 1w
  P5 Tagging and search                           :p5, after p2c, 4w
  P6 Faces (experimental)                         :p6, after p5, 4w
  P8 Sharing, export, polish                      :p8, after p6, 6w

  section Gates
  Encryption design review (external)             :enc, 2027-01-04, 8w
  Codec and decoder licence review                :lic, after p0, 2w
  Public evaluation sets and model benchmark      :eval, after p2c, 2w
  Security review                                 :sec, after p6, 4w
  v1.0                                            :milestone, m1, after p7 p8, 0d
```

| Staffing | v1.0 | With 20% allowance |
|---|---|---|
| One developer, phases in order | 51 weeks, about 13 December 2027 | 61 weeks, about 21 February 2028 |
| Two developers, tracks as charted | 26 weeks, about 21 June 2027 | 32 weeks, about 2 August 2027 |

One-developer phase end dates, without allowance: Phase 0 on 18 January 2027, Phase 1 on 29 March, Phase 2 on 24 May, Phase 3 on 19 July, Phase 4 on 9 August, Phase 5 on 6 September, Phase 6 on 4 October, Phase 7 on 1 November, Phase 8 on 13 December 2027.

Notes on the two-developer chart:

- Track B's six weeks of Phase 2 are the parts that need only the storage adapter interface and the job queue (OP-013 and OP-022, which Track A delivers in its first weeks): metadata, thumbnails, RAW, video, the upload UI against a mocked API, fixtures and performance CI. The resumable upload API, media delivery and the client switch need the encryption library and land in the joint week.
- Phase 5's backend (OP-048 to OP-050) needs only Phase 2. Its UI (OP-051, OP-052) needs the filter bar (OP-037), which Track A finishes about four weeks into Phase 3. The order inside Phase 5 is arranged for that, and there is no slack.
- Phase 7 needs places (Phase 4) and people (Phase 6). It is last on Track A for that reason.
- The schedule has no slack. Use the right-hand column when quoting a date.

Dependencies that are not code:

- **Encryption design review.** The format in [03 section 5](./03-architecture.md#5-encryption-at-rest) is written up in the first weeks (OP-017) and sent to an outside reviewer. Code can proceed, but v0.4 must not be announced as safe for real libraries until the review is recorded, and the README says so until then.
- **Codec and decoder licences** ([09 R7](./09-risks-and-open-questions.md#1-risk-register)) are checked before the worker image is published (OP-032).
- **Public evaluation sets** ([05 section 7.1](./05-classification-and-search.md#71-data-sets), [06 section 8.1](./06-faces-and-people.md#81-data)): each dataset's terms are read and recorded before Phase 5 starts. No owner labelling is needed.
- **Security review** before v1.0 (OP-068).
- **Owner decisions** still open in [09 section 2.2](./09-risks-and-open-questions.md#22-open): Q19 (shared household library) before Phase 1 ends; Q20 (local-disk storage) before Phase 1 ends; the rest before the phase they affect.

There is no legal-review gate. Faces ship as an experimental opt-in ([06](./06-faces-and-people.md)).

## 3. Phase detail

### Phase 0: Foundation (4 weeks)

**Goal.** The existing client is safe to change and honest about what it does. No new user-facing capability; the library stays in `localStorage` until Phase 2 replaces it.

**Scope.** Test harness and characterization tests; split `src/App.tsx`; self-host the font, add a CSP and a test that forbids third-party requests; full license text, notices file, DCO check and `CONTRIBUTING.md`; router, error boundary and small-screen navigation; viewer as an accessible modal; upload-count, re-selection, search-shortcut, file-share and albums fixes, with a quota guard and corrected README copy; i18n scaffold; design tokens and UI primitives extracted from the existing CSS. OP-001 to OP-009.

**Exit criteria.**

- Zero requests to third-party origins on any route (automated).
- The viewer passes axe with zero serious violations; Esc, arrows and focus restore work.
- A `localStorage` quota error produces a visible message instead of silent loss.
- Every item B1–B21 in [01](./01-current-state.md) is fixed or has an open issue with a phase.
- CI runs lint, type-check, unit, component and end-to-end tests on Chromium, Firefox and WebKit, and checks DCO sign-off.

### Phase 1: Server core (10 weeks)

**Goal.** A server someone can install, sign in to, and connect to their own bucket, with encryption and key handling that have been written down and reviewed. No photos yet.

**Scope.** FastAPI skeleton, schema v1, Python toolchain and CI; owner setup, password sign-in, sessions, invites, roles; passkeys; storage adapter interface with a conformance suite; S3-compatible adapter; GCS adapter; bucket connection wizard with misconfiguration checks; encryption design document and external review; envelope encryption library with range reads; master-key lifecycle, recovery kit, rotation, encrypted database backups and restore; web client sign-in and setup wizard; compose deployment, multi-arch images, TLS profile, threat model, audit log, rate limits. OP-010 to OP-021.

**Exit criteria.**

- `docker compose up` plus the setup wizard gives a signed-in owner and a connected bucket in under 15 minutes on a clean machine, following only the README.
- The adapter conformance suite passes against AWS S3, MinIO, one other S3-compatible provider and GCS (the cloud runs are manual or scheduled, not per-PR).
- The wizard refuses a publicly readable bucket and warns on versioning and lifecycle rules.
- Encrypt → store → range-read → decrypt round trips are covered by tests with published test vectors; a bucket dump of a test instance contains no plaintext.
- Setup cannot finish without confirming the recovery kit. Starting with a wrong master key fails with an explanation.
- Master-key rotation completes without rewriting objects. A backup written to the bucket restores into an empty instance.
- Password and passkey sign-in work on Chrome, Firefox and Safari (macOS and iOS).
- The encryption design document is merged and has been sent for review.

### Phase 2: Upload and media pipeline (8 weeks)

**Goal.** Photos, RAW files and videos go in through the browser, are encrypted into the bucket, and come back as thumbnails, previews and playable video. The client runs on the server's data.

**Scope.** Job queue and worker; resumable chunked upload with streaming encryption and SHA-256 dedupe; upload UI with folders, queue and resume; metadata extraction and capture-date resolution; thumbnails and previews with libvips, HEIC and AVIF; RAW; video probe, poster and H.264 proxy; decrypting media endpoints with range support and caching; client moved to the server library with live updates, and migration of a 0.1.0 `localStorage` library; trash with purge and a real storage meter; codec and decoder licence review; synthetic library generator and performance CI. OP-022 to OP-033.

**Exit criteria.**

- 1,000 JPEGs (about 3.5 GB) upload and become visible in under 6 minutes on the reference setup, where the 100 Mbit/s link to the bucket is the limit; an interrupted upload resumes; re-uploading the same folder reports every file as already present.
- JPEG, PNG, WebP, GIF, AVIF, TIFF, HEIC, rotated images, the RAW fixture set and the video fixture set all display or play in Chrome, Firefox and Safari, including iOS.
- A RAW + JPEG pair shows as one item; an undecodable RAW is stored and shown with a placeholder.
- Video seeking works through the decrypting range endpoint.
- No library data is written to `localStorage`. An existing 0.1.0 library is offered for upload and removed only after counts match.
- Purging Trash removes the objects from the bucket (verified by listing).
- The data model in [03 section 8](./03-architecture.md#8-data-model) is implemented; later changes are additive migrations.
- The licence review is recorded and the image ships its notices.

### Phase 3: Timeline, sorting and layouts (8 weeks)

**Goal.** Deliver "the easiest sorting with date, month, location, … and others" and the four layouts, for everything that does not need a model.

**Scope.** Timeline index endpoint and client layout worker; virtualized justified timeline with day/month/year grouping and scrubber; facet query engine; filter bar, chips, sort and URL state (date, place, camera, type and format, favorites, albums, no-location, user tags); view switcher, list view and bento grid; modal viewer with zoom, video, RAW and info panel; keyboard grid and accessible selection; many-to-many albums; date correction; Safari and iOS conformance pass. OP-034 to OP-043.

**Exit criteria.**

- The acceptance tests in [04 section 10](./04-browse-sort-filter.md#10-acceptance-tests-for-this-spec) pass, including the 100k scroll and facet budgets, on all three browser engines.
- Switching between timeline, list and bento keeps filters, selection and position.
- A URL opened on a second signed-in device reproduces the view.
- The manual pass on iOS Safari finds no feature that is missing or degraded relative to desktop Chrome, other than the platform limits listed in [02 section 6.6](./02-product-requirements.md#66-browser-support).

### Phase 4: Map and places (3 weeks)

**Goal.** The library can be browsed on a map with tiles served by the user's own server.

**Scope.** Tile serving from the bundled world archive and from extracts in the bucket, with a range proxy, cache and the owner's extract action; map route with points endpoint, clusters, heatmap, time slider and strip; place search, places list and place pages; set-location flow. OP-044 to OP-047. (Reverse geocoding itself runs at upload from Phase 2.)

**Exit criteria.**

- 100k geotagged points load, cluster and render within 1.5 s; pan and zoom hold the frame budget.
- With the map open, the browser contacts no host but the server (automated), on all three engines.
- A regional extract added by an owner is served from the bucket and visibly raises map detail.
- The performance table in [07 section 9](./07-map-and-places.md#9-performance-targets) passes.

### Phase 5: Tagging and search (4 weeks)

**Goal.** Automatic tags and natural-language search that meet their targets on public benchmarks, running on the server.

**Scope.** Model registry with pinned, verified fetch and the owner switch; embedding stage on onnxruntime with pgvector storage; public evaluation sets, benchmark harness and model decision; zero-shot tagging over the taxonomy and type detection; suggestion UX and correction loop; query parser and semantic search. OP-048 to OP-052.

**Exit criteria.**

- Targets in [05 section 7.2](./05-classification-and-search.md#72-metrics-and-targets) are met on the public sets and recorded with dataset versions and terms.
- 10k photos index in under 45 minutes on the reference CPU; indexing survives a worker restart.
- With smart search off there are no embeddings, no model files are fetched, and every Phase 2 to 4 feature works.
- Search text does not appear in server access logs (automated check).

### Phase 6: Faces, experimental (4 weeks)

**Goal.** Opt-in face grouping with a People UI, labelled experimental, with deletion that works.

**Scope.** Instance and per-user switches with the warning text, settings, delete-all, the `OPENPHOTOS_FACES` flag and the operator responsibilities page; detection and embedding stages; clustering and incremental assignment; People, Person and Suggestions screens with merge, split, hide and "not this person"; People facet; evaluation on public datasets. OP-053 to OP-057.

**Exit criteria.**

- With the feature off: zero face rows, zero face-crop objects, no face jobs (automated). With the flag off: no face routes exist.
- "Delete all face data" leaves zero rows and zero objects, and states what backups and bucket versioning still hold (automated for the first part).
- Targets in [06 section 8.2](./06-faces-and-people.md#82-metrics-and-targets) are measured on the public sets and published, whether met or not. If purity is under 0.90 the thresholds are raised until it is, and the lower coverage is documented.
- Merge takes two clicks; a split is never undone by re-clustering.
- The warning, the operator page and the "experimental, not legally reviewed" statement are in the product and the README.

### Phase 7: Graph view (4 weeks)

**Goal.** The graph of people, places and events specified in [12](./12-graph-view.md), with a table equivalent.

**Scope.** Event segmentation and graph aggregates with their endpoints; canvas rendering with sigma.js, layout worker and node styles; focus, expand, filters and viewer integration; connections table, keyboard model and performance tests. OP-058 to OP-061.

**Exit criteria.**

- The acceptance criteria in [12 section 11](./12-graph-view.md#11-acceptance-criteria) pass.
- The graph is useful with faces off (places and events only), checked in a usability pass with three people.

### Phase 8: Sharing, export and polish (6 weeks)

**Goal.** Complete v1.0: links other people can open, a way out with all data, and the operational pieces that make it safe to rely on.

**Scope.** (Public share links were dropped, [11 Q20](./11-decisions.md); album sharing by email moved to the first milestone.) Location and metadata removal on share and export; streamed export with sidecars and import of an export; bucket recovery tool; smart albums and near-duplicate review; re-key job and rotation UI; security review, upgrade tests, installable app shell, documentation and a static demo. OP-062 to OP-068.

**Exit criteria.**

- An expired or revoked link returns 410/404 and its content is not retrievable; a shared JPEG contains no GPS tags when "Remove location" is on.
- Export → erase → import reproduces counts, albums, favorites, dates, locations and user tags (automated round trip).
- `openphotos recover` restores every original from a bucket and a master key with no database (automated on a test instance).
- Re-keying a test library leaves every object readable and no object under the old key.
- Upgrade from each previous release to v1.0 passes with data intact.
- The security review is done and its high and critical findings are fixed.
- All success metrics in [02 section 7](./02-product-requirements.md#7-success-metrics) pass.

## 4. First two weeks

A concrete, ordered list of pull requests for work starting Monday 21 December 2026. Each is small enough to review in one sitting (target under 400 changed lines, excluding lockfiles and the license text). The first table is ten working days for one developer on the client. The second is the same ten days for a second developer on the server, if there is one.

### Developer 1: make the client safe to change

| # | PR | Issue | What it contains | Done when |
|---|---|---|---|---|
| 1 | Add test harness and characterization tests | OP-001 | Vitest + Testing Library + Playwright (Chromium, Firefox, WebKit); `npm test`, `npm run e2e`; CI steps. Tests that pin current behavior: upload adds a card, favorite toggles, select + remove, search filters, viewer opens. | CI is green and fails if any of those behaviors change. |
| 2 | Reformat and split `App.tsx`, no behavior change | OP-002 | One statement per line; move to `src/components/` (Icon, Sidebar, TopBar, PhotoGrid, PhotoCard, Viewer, Toast, SelectionBar, EmptyState), `src/store/library.ts` (state + the existing `localStorage` code behind an interface the server client will later implement), `src/upload/addFiles.ts`. | PR 1's tests pass unchanged. No file over 150 lines. |
| 3 | Self-host Manrope; CSP; block third-party requests | OP-003 | Add `@fontsource-variable/manrope`; delete the `@import` in `src/index.css:1`; `Content-Security-Policy` with `default-src 'self'` in dev and preview; Playwright test that fails on any request to another origin. | Network panel shows only same-origin requests. |
| 4 | Full AGPL-3.0 text, notices and DCO | OP-004 | Replace `LICENSE` with the unmodified license text; `NOTICE` with the copyright line; `THIRD_PARTY_NOTICES.md`; `CONTRIBUTING.md` describing `Signed-off-by`; CI checks for unlisted dependencies and for missing sign-off. | GitHub detects the license as AGPL-3.0; a commit without sign-off fails CI. |
| 5 | Viewer as a modal dialog | OP-006 | `showModal()`; Esc; ←/→ within the visible list; focus restore; store the active id instead of a photo copy (fixes the stale favorite label). Component tests + axe. | Keyboard-only user can open, navigate, favorite, close. |
| 6 | Counts, re-selection and quota guard | OP-007 (first part) | Count only added files; list skipped files with reason; reset the input value; keep selection order; catch `QuotaExceededError` and say what was not saved. Unit tests. | Selecting 7 images and 3 PDFs says "7 photos added, 3 skipped". Filling storage shows a message. |

### Developer 2 (if available): start the server

| # | PR | Issue | What it contains | Done when |
|---|---|---|---|---|
| S1 | `server/` skeleton and toolchain | OP-010 (first part) | FastAPI app with settings and `/api/health`; `uv` project, ruff, pyright, pytest; development compose with Postgres (pgvector image) and MinIO; CI job. | `docker compose -f compose.dev.yml up` serves the health route; CI runs server tests. |
| S2 | Schema v1 and migrations | OP-010 (second part) | SQLAlchemy models and the first Alembic migration for users, sessions, libraries, assets, stored objects, uploads and jobs, per [03 section 8](./03-architecture.md#8-data-model). | Migration applies to an empty database and round-trips in tests. |
| S3 | Storage adapter interface, filesystem adapter, conformance suite | OP-013 | The `ObjectStore` protocol; `FileStore`; a parametrized test suite covering put, get, range, multipart, list, delete. | The suite passes against `FileStore`. |
| S4 | S3-compatible adapter | OP-014 | `S3Store` on aioboto3 with endpoint, region and path-style settings; the conformance suite runs against MinIO in CI. | Suite green against MinIO; a manual run against AWS S3 is recorded. |
| S5 | Encryption design document, draft | OP-017 | `docs/design/encryption.md`: threat model, key hierarchy, object format, rotation and recovery, test-vector plan. Sent to the outside reviewer the day it merges. | Merged as a draft; review requested. |

A single developer does the first table, but should still write the encryption draft (S5) in week 1 and move PR 6 to week 3: the outside review is the longest wait in the plan.

### Weeks 3 and 4: finish Phase 0

Router, error boundary and mobile tab bar (OP-005); the rest of OP-007 (search shortcut, file share, albums interim fix, README and copy correction); i18n scaffold (OP-008); design tokens and UI primitives (OP-009). Then tag v0.2.

### In parallel from day one (owner, not code)

1. Find an outside reviewer for the encryption design ([09 Q12](./09-risks-and-open-questions.md#22-open)).
2. Answer Q19 and Q20 in [09](./09-risks-and-open-questions.md#22-open).
3. Create accounts for conformance testing: one AWS S3 bucket, one GCS bucket, one other S3-compatible provider. Keep the credentials out of the repository; scheduled CI uses repository secrets.
4. Create GitHub labels and milestones and paste the Phase 0 and Phase 1 issues from [10](./10-backlog.md).

## 5. Release and quality gates

Every release, from v0.2:

- All CI checks pass: lint, types, unit, component, API, storage conformance (MinIO), end-to-end on Chromium, Firefox and WebKit, axe, third-party-request test, performance budgets for the phases shipped so far, notices check, DCO check.
- Manual pass on Chrome, Edge and Firefox (desktop), Safari on macOS, Safari on iOS and iPadOS, and Chrome and Firefox on Android: sign in with password and passkey, upload 50 mixed files including HEIC, a RAW and a video, browse in each view, filter, open the viewer, play a video, share, trash, export (from v1.0). A difference between browsers is a bug, not a caveat.
- Upgrade test from the previous release: migrate the database, read objects written by the old version.
- From v0.3: restore drill from bucket and recovery kit.
- Changelog entry written for operators and users, stating any change to what is stored, where, or what the server downloads.
- No open bug labelled `data-loss` or `security`.

## 6. What could reorder the roadmap

| If… | Then |
|---|---|
| The encryption review finds a design flaw | Fix before v0.4 is recommended for real libraries. If the object format changes after objects exist, ship a migration job; this is why the format carries a version byte. |
| RAW or video overruns | Cut scope inside Phase 2 in this order: video hover preview, RAW develop fallback (embedded previews only), proxy transcode (serve originals where the browser can play them). Storage of the originals is never cut. |
| The owner wants something usable sooner | v0.5 (end of Phase 3) is the first release that is a complete photo library without map, search, faces or graph. Phases 4 to 7 can then ship in any order that respects their dependencies. |
| Faces evaluation misses its targets | It is experimental: ship with raised thresholds and published numbers, or hold it out of v1.0 without affecting anything except person nodes in the graph. |
| The graph view proves less useful than hoped in the Phase 7 usability pass | Ship it labelled as a preview and keep the Connections table; it is the last feature phase and does not block Phase 8. |
| A second developer joins late | Give them Phase 5 as soon as Phase 2 is done; it has the cleanest boundary. |
| The owner later wants an end-to-end mode | It is a new programme of work after v1.0 (design in OP-069), and it would switch off server ML and search for libraries that use it. |
