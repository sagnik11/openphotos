# 01. Current state: completed vs pending

Back to [index](./README.md). Next: [02 Product requirements](./02-product-requirements.md).

Audited 2026-12-20 at commit `04f4b47`. The repository has two commits, both from 2026-08-02. Version 0.1.0. Phase numbers and backlog ids in this file were renumbered on 2026-12-20 to follow [11-decisions.md](./11-decisions.md), [08](./08-roadmap.md) and [10](./10-backlog.md); the findings themselves are unchanged.

## Summary

- The whole app is one React component: `src/App.tsx` (36 lines, written in a dense one-statement-per-line style), styled by `src/App.css` (19 lines) and `src/index.css` (2 lines).
- Stack: React 19, TypeScript 6, Vite 8, oxlint (`package.json:14-26`). No runtime dependencies other than React. No backend. No tests.
- What exists is a visual shell with import, favorites, selection and a lightbox. It stores everything in `localStorage`, which limits a real library to a handful of photos.
- None of the four things the owner asked for exist yet: classification, face identification, map, and sorting by date/month/location/people.

## A. Works

These behave the way a user would expect.

| Feature | Evidence | Notes |
|---|---|---|
| Pick multiple image files from a file dialog | `src/App.tsx:29` (`<input type="file" accept="image/*" multiple>`), `src/App.tsx:23` | Non-image files are skipped by MIME prefix check. See B7 for the count bug. |
| Responsive masonry grid, 2 / 3 / 4 / 5 columns | `src/App.css:12`, `:17`, `:18`, `:19` | CSS `columns`. Reads top-to-bottom per column, so chronological order zigzags. Replaced in Phase 3. |
| Sidebar navigation at ≥ 60rem | `src/App.css:7`, `:18`; `src/App.tsx:28` | Below 60rem the sidebar is hidden and there is **no other way to switch views**. See B16. |
| Photos and Favorites views | `src/App.tsx:21` | |
| Favorite toggle on a card | `src/App.tsx:24`, `:33` | |
| Multi-select and selection bar | `src/App.tsx:32`, `:33` | Click-to-toggle only. No shift-range, no select-all. |
| Substring search on file name and album name | `src/App.tsx:21` | Case-insensitive `includes`. |
| Empty states for "no photos" and "no results" | `src/App.tsx:33` | |
| Toasts, auto-dismiss after 2.6 s | `src/App.tsx:20`, `:34` | `role="status"`. |
| Focus-visible outlines | `src/App.css:6` | |
| Reduced-motion support | `src/App.css:19` | |
| Design tokens (oklch palette, radius, easing) | `src/App.css:5` | Worth keeping. |
| CI: `npm ci`, lint, build on Node 22 | `.github/workflows/ci.yml:10-19` | No test step because there are no tests. |
| Community files | `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `SECURITY.md`, `.github/ISSUE_TEMPLATE/bug_report.yml`, `.github/pull_request_template.md` | |

## B. Works but broken or misleading

Items B1 to B15 are the 15 gaps from the audit. B16 to B21 are extra findings from re-reading the source for this plan. Each fix names the phase and backlog item in [10-backlog.md](./10-backlog.md).

### B1. Storage cannot hold a real library and fails without warning

- **Evidence.** Each file is read with `FileReader.readAsDataURL` and the base64 string is kept in the `Photo.url` field (`src/App.tsx:23`). The whole array is serialized to `localStorage['openphotos.library']` on every state change, with no `try/catch` (`src/App.tsx:19`). The grid `<img>` uses the same full-size data URL (`src/App.tsx:33`).
- **User impact.** `localStorage` allows roughly 5 to 10 MB per origin and base64 inflates files by about 33%. Two or three phone photos fill it. The next write throws `QuotaExceededError` inside an effect; the photos stay visible in memory, then vanish on reload. Every favorite toggle rewrites the entire library synchronously on the main thread. The grid decodes full originals, so scrolling is slow and memory-heavy.
- **Fix (Phases 1 and 2).** Originals encrypted in the user's bucket and metadata in Postgres on the self-hosted server ([03](./03-architecture.md)); 256 px thumbnails and 2048 px previews made by the server worker; the existing key offered for upload and then removed. A quota guard in Phase 0 stops the silent failure in the meantime. OP-007, OP-023, OP-026, OP-029, OP-030.

### B2. Albums are a hardcoded label

- **Evidence.** Every import gets `album:'Imports'` (`src/App.tsx:23`). The type is a single string (`src/App.tsx:5`). The Albums view filter accepts every photo (`view==='albums'` in `src/App.tsx:21`), so the full grid renders under the album cards (`src/App.tsx:31`, `:33`). Clicking an album card switches to Photos and types the album name into search (`src/App.tsx:31`), which also matches any file whose name contains "Imports".
- **User impact.** There is no way to create, rename, or fill an album. The Albums page looks identical to Photos with one extra button.
- **Fix.** Phase 0 stops the Albums view from rendering all photos (OP-007). Phase 3 adds many-to-many albums with create, rename, delete, add and remove (OP-041).

### B3. Dates are file-modified times; there is no timeline and no sorting

- **Evidence.** `createdAt:file.lastModified||Date.now()` (`src/App.tsx:23`). No grouping or sort code exists. New imports are prepended in the order their `FileReader` callbacks fire (`src/App.tsx:23`), which is not deterministic.
- **User impact.** A photo taken in 2019 and copied last week shows last week's date. The order of the grid after a multi-file import is effectively random. The owner's top request, "easiest sorting with date, month, location, people", has no starting point.
- **Fix (Phases 2 and 3).** EXIF `DateTimeOriginal` with offset handling at upload (OP-025); timeline grouping, sort control, facets (OP-035 to OP-037). Spec in [04](./04-browse-sort-filter.md).

### B4. No EXIF parsing

- **Evidence.** No metadata code in `src/App.tsx`; no EXIF library in `package.json:14-17`.
- **User impact.** No GPS (so no map), no camera or lens, no capture date. Orientation relies on the browser applying EXIF rotation to `<img>`, which is the default in current browsers but will not carry over to canvas-generated thumbnails unless handled.
- **Fix (Phase 2).** ExifTool in the server worker; orientation applied when generating thumbnails. OP-025, OP-026.

### B5. Share sends a base64 string

- **Evidence.** `navigator.share({title, text, url:p.url})` where `p.url` is a `data:` URL; the fallback writes the same string to the clipboard and says "Photo link copied" (`src/App.tsx:26`). A cancelled share sheet rejects with `AbortError`, which is not caught.
- **User impact.** On most platforms the share target receives nothing usable. On desktop the user gets several megabytes of base64 on the clipboard and a toast that calls it a link.
- **Fix (Phase 0).** `navigator.share({ files: [file] })` when `navigator.canShare` allows it, otherwise download the file (OP-007). Sharing with other people is by album, to their email address and account (SHR-5); public links were dropped.

### B6. "Remove" is a permanent delete with a soft-sounding toast

- **Evidence.** `remove` filters the photo out of state and shows "Moved out of your library" (`src/App.tsx:25`). No confirmation, no undo.
- **User impact.** One mis-click on the selection bar deletes the only copy held in the app.
- **Fix (Phase 2).** Trash with `trashedAt`, "Moved to Trash · Undo" toast, 30-day purge, explicit "Delete permanently". OP-031.

### B7. Import toast counts skipped files

- **Evidence.** The toast uses `files.length`, but non-images returned early (`src/App.tsx:23`).
- **User impact.** Selecting 10 files of which 3 are PDFs says "10 photos added".
- **Fix (Phase 0).** Count what was imported; report skipped files and why. OP-007.

### B8. ⌘K is shown but does nothing

- **Evidence.** `<kbd>⌘ K</kbd>` in the search box (`src/App.tsx:29`); no `keydown` listener anywhere.
- **User impact.** A visible affordance that fails. It also shows ⌘ on Windows and Linux.
- **Fix (Phase 0).** Implement `Ctrl/⌘+K` and `/` to focus search; show the right modifier per platform. OP-007.

### B9. Lightbox is not a modal dialog

- **Evidence.** `<dialog open …>` (`src/App.tsx:34`). The `open` attribute shows the element non-modally: no top layer, no inert background, no focus move, no Esc handling. There are no previous/next controls.
- **User impact.** Keyboard users can tab behind the lightbox, Esc does nothing, focus is not returned to the card on close, and you cannot move between photos without closing.
- **Fix (Phase 0).** `showModal()`, Esc, ←/→, focus restore, labelled by the photo title. OP-006.

### B10. Storage meter is fake

- **Evidence.** `width: Math.min(100, photos.length*4)%` (`src/App.tsx:28`).
- **User impact.** The bar reads 100% at 25 photos regardless of real usage, while the real limit (B1) is hit much earlier with no indication.
- **Fix (Phase 2).** Bytes stored in the user's bucket, split into originals and derived files, as reported by the server. OP-031.

### B11. A privacy-first app calls Google on every load

- **Evidence.** `@import url('https://fonts.googleapis.com/css2?family=Manrope…')` (`src/index.css:1`).
- **User impact.** Every visit sends the user's IP address and user agent to Google and blocks first paint on a third-party request. It contradicts `README.md:47` ("Private by default") and breaks offline use.
- **Fix (Phase 0).** Self-host Manrope via `@fontsource-variable/manrope` (SIL OFL 1.1). Add a Playwright test that fails on any request to a non-app origin. OP-003.

### B12. LICENSE is a stub

- **Evidence.** `LICENSE` is 10 lines and says the full text "is incorporated here by reference" (`LICENSE:10`).
- **User impact.** AGPL-3.0 section 4 expects recipients to get a copy of the license with the program. A link is not a copy; GitHub's license detection and downstream packagers may not recognize it.
- **Fix (Phase 0).** Replace with the full, unmodified AGPL-3.0 text; keep the copyright line in a `NOTICE` or file headers. OP-004.

### B13. Import breadth

- **Evidence.** Only a file input exists (`src/App.tsx:29`). No drop handlers, no directory picker, no hashing, no HEIC decode, no export code.
- **User impact.** iPhone HEIC files import but will not display in Chrome or Firefox (verify current browser support). Re-importing the same files creates duplicates. Nothing can be taken back out.
- **Fix.** Phase 2: drag-and-drop, folders, SHA-256 duplicates, HEIC, RAW and video (OP-023, OP-024, OP-026 to OP-028). Phase 8: export (OP-064).

### B14. Platform features absent

- **Evidence.** No server code, no service worker, no manifest in `index.html:1-15`, no i18n, no error boundary in `src/main.tsx:6-10`, no test runner in `package.json:8-13`.
- **User impact.** Any runtime error blanks the page. The app does not work offline even though it has no server.
- **Fix.** Error boundary and tests in Phase 0; server in Phase 1; installable app shell in Phase 8. There is no offline mode in the plan: the server is required.

### B15. Single-component structure

- **Evidence.** All state, storage, import, and rendering live in `App()` (`src/App.tsx:15-36`), with several statements per line.
- **User impact.** None directly. For contributors, every change touches the same lines and reviews are hard.
- **Fix (Phase 0, first PRs).** Add characterization tests, then split into `src/store`, `src/import`, `src/views`, `src/components`, `src/workers` with no behavior change. OP-001, OP-002.

### Additional findings

| # | Finding | Evidence | Impact | Fix |
|---|---|---|---|---|
| B16 | No navigation on small screens | Sidebar is `display:none` below 60rem (`src/App.css:7`, `:18`); no alternative nav in `src/App.tsx:29` | On a phone you cannot reach Favorites or Albums | Bottom tab bar under 60rem. OP-005 |
| B17 | Lightbox favorite label goes stale | `active` holds a copy of the photo (`src/App.tsx:17`, `:33`); `favorite()` updates `photos` only (`src/App.tsx:24`); label reads `active.favorite` (`src/App.tsx:34`) | Pressing Favorite in the lightbox changes the data but the button still says "Favorite" | Store the active id, derive the photo. OP-006 |
| B18 | Re-selecting the same files does nothing | Input value is never reset (`src/App.tsx:29`) | After removing a photo, choosing the same file again does not fire `onChange` | Reset `input.value` after reading. OP-007 |
| B19 | Touch targets below the stated 44 px | Select and favorite buttons are 36 px (`src/App.css:12`); selection-bar buttons 38 px (`src/App.css:11`) | Passes WCAG 2.2 AA (24 px minimum) but not the 44 px the CSS header claims | Raise to 44 px hit area. OP-040 |
| B20 | Selection bar is a live region containing buttons | `role="status"` on the bar (`src/App.tsx:32`) | Screen readers may read the button labels on every selection change | Split into a toolbar plus a separate status text. OP-040 |
| B21 | Copy says "memories" and "upload" | `src/App.tsx:30`; class `upload-btn` and icon name (`src/App.tsx:29`); `README.md:3` | "Upload" implies bytes leave the device, which they do not | Say "add" until Phase 2 makes "upload" accurate; "photos" for counts. OP-007 |

## C. Not started

| Area | What is missing | Spec | Phase |
|---|---|---|---|
| Server, accounts, storage | API, Postgres, accounts and passkeys, storage adapters for the user's bucket, encryption at rest, backups | [03](./03-architecture.md) | 1 |
| Upload pipeline | Resumable upload, worker, thumbnails, multi-device sync | [03](./03-architecture.md) | 2 |
| EXIF and metadata | Capture date, timezone, GPS, camera, lens, orientation | [03](./03-architecture.md) | 2 |
| Formats | HEIC, RAW and video decode | [03](./03-architecture.md) | 2 |
| Duplicates | Exact (SHA-256), near (perceptual hash) | [03](./03-architecture.md) | 2, 8 |
| Timeline | Day/month/year grouping, scrubber | [04](./04-browse-sort-filter.md) | 3 |
| Sorting and filtering | Sort control, facets for date, place, people, camera, type, tags, favorites, albums, no-location; URL state | [04](./04-browse-sort-filter.md) | 3 |
| Views | List view, bento grid, modal viewer, view switcher | [04](./04-browse-sort-filter.md) | 3 |
| Real albums | Many-to-many membership, CRUD, smart albums | [02](./02-product-requirements.md) | 3, 8 |
| Map and places | Clustered map, heatmap, place pages, set-location | [07](./07-map-and-places.md) | 4 |
| Classification | Auto-tags, semantic search | [05](./05-classification-and-search.md) | 5 |
| Faces and people | Detection, clustering, People UI, experimental opt-in | [06](./06-faces-and-people.md) | 6 |
| Graph view | People, place and event graph with a table equivalent | [12](./12-graph-view.md) | 7 |
| Sharing | Share whole albums by email; account required | [02](./02-product-requirements.md) | 8 |
| Export | ZIP of originals with JSON and XMP sidecars; recovery from bucket and key | [03](./03-architecture.md) | 8 |
| Installable app | Manifest, service worker for the app shell | [03](./03-architecture.md) | 8 |
| Quality | Unit, component and end-to-end tests; performance budgets; axe checks; i18n | [02](./02-product-requirements.md) | 0 onward |

## D. Where README.md overstates

The README is mostly honest about the roadmap and includes a note about storage limits (`README.md:16-17`). The "What works today" list (`README.md:5-14`) is where it gets ahead of the code.

| README claim | Line | Reality | Suggested wording until fixed |
|---|---|---|---|
| "upload, organize, search, and share memories" | `README.md:3` | Nothing is uploaded; organize is favorites only; share is broken (B5) | "import, browse and favorite photos locally" |
| "Search by photo name or album" | `README.md:9` | True literally, but every album is "Imports" (B2) | "Search by file name" |
| "Favorite, select, and remove photos" | `README.md:10` | Remove is permanent with no undo (B6) | Add "(permanent)" |
| "Browse album groupings" | `README.md:11` | One hardcoded group; the view shows all photos (B2) | Remove until Phase 3 |
| "share with the native Share API" | `README.md:12` | Shares a data URL, not a file (B5) | Remove until OP-007 lands |
| "Persist your library locally in the browser" | `README.md:13` | Until the `localStorage` quota, after which writes fail silently (B1) | "Persists a few photos; see storage note" |
| "Respect keyboard navigation" | `README.md:14` | Tab order and focus rings work; lightbox has no Esc/arrows/focus trap; ⌘K is decorative (B8, B9) | "Visible focus styles and reduced-motion support" |
| "never uploaded to a server" | `README.md:17` | Photos are not, but the page requests fonts from Google (B11) | Accurate once OP-003 lands |
| "The current client has no runtime dependencies beyond React" | `README.md:55` | True for npm; the Google Fonts request is a runtime network dependency | Accurate once OP-003 lands |
| `[AGPL-3.0](./LICENSE)` | `README.md:59` | LICENSE is a stub (B12) | Accurate once OP-004 lands |

Updating the README to match reality is part of OP-007, scheduled for weeks 3 and 4 of Phase 0 ([08](./08-roadmap.md#4-first-two-weeks)).
