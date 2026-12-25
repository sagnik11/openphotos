# 10. Backlog

Back to [index](./README.md). Previous: [09 Risks and open questions](./09-risks-and-open-questions.md).

70 issues, grouped by phase and epic, in the order they should be started. Each block can be pasted into a GitHub issue: the heading is the title, the rest is the body. Phases and exit criteria are in [08](./08-roadmap.md). Rebuilt on 2026-12-20 for the decisions in [11](./11-decisions.md); issue numbers from the earlier draft no longer apply.

## Conventions

**Sizes.** S: up to 1 day. M: 2 to 4 days. L: 1 to 2 weeks. Anything larger must be split before work starts. Phase estimates in [08](./08-roadmap.md) count S as 0.5 day, M as 2.5 days and L as 6 days.

**Labels to create.**

| Group | Labels |
|---|---|
| Phase | `phase:0` … `phase:8`, `phase:later` |
| Type | `type:bug`, `type:feature`, `type:chore`, `type:docs`, `type:research` |
| Area | `area:web`, `area:server`, `area:auth`, `area:storage`, `area:crypto`, `area:upload`, `area:pipeline`, `area:media`, `area:timeline`, `area:filters`, `area:views`, `area:viewer`, `area:albums`, `area:map`, `area:ml`, `area:search`, `area:faces`, `area:graph`, `area:share`, `area:export`, `area:deploy`, `area:infra`, `area:i18n` |
| Cross-cutting | `a11y`, `privacy`, `security`, `performance`, `data-loss`, `legal`, `good first issue` |

**Milestones.** One per release: v0.2 (Phase 0), v0.3, v0.4, v0.5, v0.6, v0.7, v0.8, v0.9, v1.0.

**Definition of done for every issue.** Tests added or updated; lint, types and CI green on Chromium, Firefox and WebKit where UI is touched; no new third-party request from the browser; strings go through i18n; keyboard path works; new dependencies listed in `THIRD_PARTY_NOTICES.md`; commits signed off (DCO); nothing in UI or docs describes the encryption as end-to-end.

---

## Phase 0: Foundation (v0.2)

### Epic: Safe to change

#### OP-001 · Add test harness and characterization tests

**Labels:** `phase:0` `type:chore` `area:infra` · **Size:** M · **Depends on:** none

Add Vitest, Testing Library and Playwright. Write tests that pin today's behavior of `src/App.tsx` so the refactor in OP-002 can be verified.

**Acceptance criteria**
- [ ] `npm test` runs unit and component tests; `npm run e2e` runs Playwright against `vite preview` on Chromium, Firefox and WebKit.
- [ ] Tests cover: adding files adds cards, favorite toggle, select and remove, search filter, viewer open and close, empty states.
- [ ] CI (`.github/workflows/ci.yml`) runs both and fails on a failing test.
- [ ] axe-core is wired into Playwright with a helper `expectNoSeriousViolations(page)`.

#### OP-002 · Split `App.tsx` into modules with no behavior change

**Labels:** `phase:0` `type:chore` `area:web` · **Size:** M · **Depends on:** OP-001

Reformat to one statement per line and move code into `src/components/`, `src/store/`, `src/upload/`, `src/views/`.

**Acceptance criteria**
- [ ] All OP-001 tests pass unchanged.
- [ ] No source file exceeds 150 lines.
- [ ] State and persistence live behind a `LibraryStore` interface in `src/store/`; the only implementation for now is the existing `localStorage` one. Components receive data and callbacks.
- [ ] No visual difference (Playwright screenshot comparison on three viewports).

#### OP-003 · Self-host Manrope, add a CSP, forbid third-party requests

**Labels:** `phase:0` `type:bug` `area:web` `privacy` `good first issue` · **Size:** S · **Depends on:** OP-001

`src/index.css:1` imports the font from Google Fonts.

**Acceptance criteria**
- [ ] Font is served from the app's origin via `@fontsource-variable/manrope`.
- [ ] Dev and preview servers send `Content-Security-Policy` with `default-src 'self'`.
- [ ] A Playwright test fails if any route requests a different origin.
- [ ] The font license (SIL OFL 1.1) is in `THIRD_PARTY_NOTICES.md`.

#### OP-004 · Full AGPL-3.0 text, third-party notices and DCO check

**Labels:** `phase:0` `type:chore` `area:infra` `legal` `good first issue` · **Size:** S · **Depends on:** none

`LICENSE` is a 10-line stub that links to the license. Contribution terms are decided: DCO, no CLA ([11 Q15](./11-decisions.md)).

**Acceptance criteria**
- [ ] `LICENSE` contains the complete, unmodified AGPL-3.0 text; the copyright line moves to `NOTICE`.
- [ ] `THIRD_PARTY_NOTICES.md` lists every runtime dependency with its license; a CI script fails when a dependency is missing from it.
- [ ] `CONTRIBUTING.md` explains `Signed-off-by` and links the DCO text.
- [ ] CI fails a pull request containing a commit without sign-off.

### Epic: Honest client

#### OP-005 · Router, error boundary and small-screen navigation

**Labels:** `phase:0` `type:feature` `area:web` `a11y` · **Size:** M · **Depends on:** OP-002

Views are component state, there is no error boundary, and below 60rem there is no navigation at all.

**Acceptance criteria**
- [ ] Routes `/photos`, `/favorites`, `/albums`, `/trash`, `/settings` exist; back/forward work.
- [ ] A per-route error boundary shows a recoverable message with "Reload" and "Copy error details".
- [ ] Below 60rem a bottom tab bar gives access to every destination.
- [ ] Unknown routes fall back to `index.html` in dev and preview.

#### OP-006 · Viewer as an accessible modal (baseline)

**Labels:** `phase:0` `type:bug` `area:viewer` `a11y` · **Size:** M · **Depends on:** OP-002

`<dialog open>` (`src/App.tsx:34`) is not modal and the favorite label goes stale. The full viewer comes in OP-039; this fixes what exists.

**Acceptance criteria**
- [ ] Opens with `showModal()`; Esc closes; focus returns to the originating card.
- [ ] ←/→ and on-screen buttons move through the visible list.
- [ ] The active item is stored by id, so the favorite label is always current.
- [ ] Component tests and an axe check pass.

#### OP-007 · Honest basics: counts, re-selection, shortcut, file share, albums, copy

**Labels:** `phase:0` `type:bug` `area:web` `good first issue` · **Size:** M · **Depends on:** OP-002

A group of small defects from [01](./01-current-state.md): B2, B5, B7, B8, B18, B21 and the README overstatements in section D. May be split into several pull requests.

**Acceptance criteria**
- [ ] The toast counts only added files and reports skipped ones with a reason; file order is preserved; the same file can be chosen again.
- [ ] A `QuotaExceededError` on save shows what was not saved instead of failing silently.
- [ ] `Ctrl/⌘+K` and `/` focus search, and the hint shows the right modifier per platform.
- [ ] Share uses `navigator.share({files})` where `canShare` allows it and otherwise downloads the file; no data URL is shared or copied.
- [ ] The Albums view no longer renders the whole library under the album cards.
- [ ] README "What works today" lists only features that pass their tests, says "photos" instead of "memories", and links to `docs/product-plan/`.

#### OP-008 · i18n scaffold

**Labels:** `phase:0` `type:chore` `area:i18n` · **Size:** M · **Depends on:** OP-002

**Acceptance criteria**
- [ ] `react-i18next` with ICU plurals; all existing strings moved to `src/locales/en.json`.
- [ ] A lint rule or test fails on hardcoded user-visible strings in components.
- [ ] Dates and numbers formatted through `Intl` helpers in one module.
- [ ] A pseudo-locale can be enabled in dev to spot untranslated text.
- [ ] A CI check fails if a locale string contains the phrase "end-to-end".

#### OP-009 · Design tokens and UI primitives

**Labels:** `phase:0` `type:chore` `area:web` `a11y` · **Size:** M · **Depends on:** OP-002

The existing palette, Manrope and tone are the design system ([11 Q18](./11-decisions.md)). Extract them so new screens reuse them.

**Acceptance criteria**
- [ ] Colors, spacing, radii and type scale from `src/App.css` are named custom properties in one file, with a dark set.
- [ ] Primitives exist with tests: Button, IconButton, Chip, Popover, Dialog, SegmentedControl, Toast, Menu.
- [ ] Each primitive meets 44 px touch targets and visible focus; contrast checked against the tokens.
- [ ] No visual change to existing screens (screenshot comparison).

---

## Phase 1: Server core (v0.3)

### Epic: Server and accounts

#### OP-010 · Server skeleton, schema v1, Python toolchain and CI

**Labels:** `phase:1` `type:feature` `area:server` `area:infra` · **Size:** L · **Depends on:** none

Create `server/` per [03 section 3.2](./03-architecture.md#32-server).

**Acceptance criteria**
- [ ] FastAPI app with typed settings and `/api/health`; `api` and `worker` entry points in one package.
- [ ] `uv` project with ruff, pyright and pytest; a CI job runs them against a real Postgres service.
- [ ] SQLAlchemy models and an Alembic migration for the tables in [03 section 8](./03-architecture.md#8-data-model) needed through Phase 2; every library-scoped table has `library_id`.
- [ ] A development compose file starts Postgres (pgvector image) and MinIO.
- [ ] The OpenAPI document is generated in CI and a TypeScript client is generated from it.

#### OP-011 · Accounts: owner setup, password sign-in, sessions, invites, roles

**Labels:** `phase:1` `type:feature` `area:auth` `security` · **Size:** L · **Depends on:** OP-010

Per [03 section 7](./03-architecture.md#7-authentication-and-users).

**Acceptance criteria**
- [ ] The first visitor creates the owner account; afterwards `/setup` is closed.
- [ ] argon2id password hashing; minimum length and common-password check.
- [ ] Sessions are random tokens stored hashed, in `HttpOnly; Secure; SameSite=Lax` cookies; state-changing requests require the custom header.
- [ ] Invite links are single use and expire after 7 days; accepting one creates a member with a private library and shows the "the operator can read your data" notice.
- [ ] Users can list and revoke their sessions; owners can disable a user and issue a reset link.
- [ ] Sign-in and invite endpoints are rate limited; tests cover lockout and backoff.
- [ ] Every query in the test suite for library data is exercised with two users to prove isolation.

#### OP-012 · Passkeys (WebAuthn)

**Labels:** `phase:1` `type:feature` `area:auth` `security` · **Size:** M · **Depends on:** OP-011

**Acceptance criteria**
- [ ] A signed-in user can register, name and remove passkeys.
- [ ] Sign-in with a passkey works without typing a password on Chrome, Firefox and Safari (macOS and iOS).
- [ ] Challenges are single use and time limited; counters are checked where the authenticator provides them.
- [ ] The library used (`@better-auth/passkey` on SimpleWebAuthn) has its license verified and recorded.

### Epic: Storage

#### OP-013 · Storage adapter interface, filesystem test adapter and conformance suite

**Labels:** `phase:1` `type:feature` `area:storage` · **Size:** M · **Depends on:** OP-010

The `ObjectStore` protocol in [03 section 4.1](./03-architecture.md#41-interface).

**Acceptance criteria**
- [ ] The protocol is defined with typed results and typed errors (not found, permission, throttled, transient).
- [ ] `FileStore` implements it for tests and development and is refused in production configuration.
- [ ] A parametrized conformance suite covers put, get, range get, head, delete (including missing keys), list with pagination, copy, and multipart start/part/finish/abort.
- [ ] Transient errors are retried with backoff inside the adapters; the suite injects faults to prove it.

#### OP-014 · S3-compatible adapter

**Labels:** `phase:1` `type:feature` `area:storage` · **Size:** M · **Depends on:** OP-013

**Acceptance criteria**
- [ ] `S3Store` on aioboto3 with endpoint URL, region and path-style settings.
- [ ] The conformance suite passes against MinIO in CI on every pull request.
- [ ] A scheduled workflow runs the suite against AWS S3 and one other S3-compatible provider using repository secrets; results are recorded in `docs/storage-providers.md` with dates.
- [ ] SDK versions are pinned; the request-checksum setting is explicit and documented per provider.
- [ ] Objects above 5 GB upload through multipart with bounded memory.

#### OP-015 · Google Cloud Storage adapter

**Labels:** `phase:1` `type:feature` `area:storage` · **Size:** M · **Depends on:** OP-013

**Acceptance criteria**
- [ ] `GCSStore` on `google-cloud-storage` with a service-account key; blocking calls run in a thread pool.
- [ ] Multipart operations of the protocol map onto resumable uploads.
- [ ] The conformance suite passes against an emulator in CI and against a real bucket in the scheduled workflow.
- [ ] The minimum IAM role set is documented.

#### OP-016 · Bucket connection wizard: credentials at rest, probes, misconfiguration checks

**Labels:** `phase:1` `type:feature` `area:storage` `security` `privacy` · **Size:** M · **Depends on:** OP-014, OP-015, OP-018

Per [03 sections 4.3 and 4.5](./03-architecture.md#43-credentials).

**Acceptance criteria**
- [ ] The owner chooses AWS S3, Google Cloud Storage or a custom S3-compatible endpoint and enters credentials; they are stored encrypted with the master key, or read from environment or secret files.
- [ ] Credentials never appear in an API response, a log line or an error message (test greps captured logs).
- [ ] `check()` runs the write/read/range/delete probe, public-access check, versioning and lifecycle inspection, instance-marker check and clock-skew check, and returns structured results.
- [ ] A publicly readable bucket blocks setup unless the owner overrides after a warning; versioning and lifecycle findings are warnings.
- [ ] The check re-runs daily and its result is shown in Settings › Storage.
- [ ] Least-privilege policy documents exist for S3 and GCS.

### Epic: Encryption

#### OP-017 · Encryption design document and external review

**Labels:** `phase:1` `type:research` `type:docs` `area:crypto` `security` · **Size:** M · **Depends on:** none

Write `docs/design/encryption.md` from [03 section 5](./03-architecture.md#5-encryption-at-rest) and get it reviewed by someone qualified outside the project.

**Acceptance criteria**
- [ ] The document covers the threat model, key hierarchy, object format, nonce construction and limits, wrapping, rotation, re-keying, backup and recovery, and what is not protected.
- [ ] Test vectors for the object format are included.
- [ ] Open "verify" items for this area in [09 section 4](./09-risks-and-open-questions.md#4-facts-flagged-verify) are resolved in the text.
- [ ] A review is requested within a week of the draft merging; findings and responses are recorded in the document.
- [ ] Until a review is recorded, the README states that the encryption design has not been independently reviewed.

#### OP-018 · Envelope encryption library

**Labels:** `phase:1` `type:feature` `area:crypto` `security` · **Size:** L · **Depends on:** OP-013, OP-017 (draft)

**Acceptance criteria**
- [ ] Streaming encrypt and decrypt in fixed-size chunks with AES-256-GCM from `cryptography`; no primitive is implemented in this repository.
- [ ] The header carries magic, format version, library id, library-key version, wrapped data key, nonce prefix and chunk size, and is authenticated with every chunk.
- [ ] Range decrypt fetches only the covering chunks; property tests compare random ranges with the plaintext.
- [ ] Reordered, truncated, spliced or bit-flipped ciphertext is rejected (tests for each).
- [ ] Memory use is bounded by the chunk size regardless of object size.
- [ ] The implementation reproduces the design document's test vectors.
- [ ] Key material never appears in logs or exception messages.

#### OP-019 · Key lifecycle and encrypted database backups

**Labels:** `phase:1` `type:feature` `area:crypto` `area:server` `data-loss` `security` · **Size:** L · **Depends on:** OP-018, OP-016

Per [03 section 5.5](./03-architecture.md#55-key-management-backup-and-rotation).

**Acceptance criteria**
- [ ] First run generates the master key file with mode 0600; the server refuses to start if the file is missing or fails the canary check, with a message that says what to do.
- [ ] The setup wizard shows the recovery kit (base32 with checksum, printable page), states that losing the key loses the library, and requires typing back the last eight characters.
- [ ] Owners are reminded every 6 months to confirm they still have the kit.
- [ ] Library keys are created wrapped by the master key and written to Postgres and to `keys/` in the bucket.
- [ ] "Rotate master key" rewraps library keys and stored credentials, shows a new kit, and rewrites no photo objects.
- [ ] A nightly job writes an encrypted database dump to `backups/` with retention; Settings shows the last success and warns after 48 hours.
- [ ] `openphotos restore` rebuilds an empty instance from a bucket and a master key; an automated test performs the full drill.

### Epic: Client and deployment

#### OP-020 · Web client: API client, sign-in and setup wizard

**Labels:** `phase:1` `type:feature` `area:web` `area:auth` · **Size:** M · **Depends on:** OP-011, OP-009

**Acceptance criteria**
- [ ] The generated TypeScript client and TanStack Query are wired in; errors arrive as codes and are translated in the client.
- [ ] `/setup` walks the owner through account, storage and recovery kit; `/sign-in` supports password and passkey.
- [ ] An expired session opens a sign-in dialog and returns to the same URL.
- [ ] A "cannot reach your server" state with retry exists.
- [ ] All screens use the OP-009 primitives and pass axe.

#### OP-021 · Deployment and security baseline

**Labels:** `phase:1` `type:feature` `area:deploy` `security` · **Size:** L · **Depends on:** OP-011, OP-019

Per [03 section 12](./03-architecture.md#12-deployment).

**Acceptance criteria**
- [ ] A production compose file with `api`, `worker` and `db`, and profiles `tls` (Caddy), `local-s3` (MinIO) and `gpu`.
- [ ] Images build for amd64 and arm64 in CI from pinned base digests, run as non-root with a read-only root filesystem, and include a generated license bundle.
- [ ] The database port is not published; the master key is mounted as a secret.
- [ ] A threat model document exists and is linked from `SECURITY.md`.
- [ ] An audit log records sign-ins, user changes, storage and key changes and feature switches.
- [ ] The self-hosting guide covers install, HTTPS, updates, backups, the restore drill, disk encryption for the database volume, and an "Operator responsibilities" page.
- [ ] A clean-machine install following only the README reaches a signed-in owner with a connected bucket in under 15 minutes (timed by someone other than the author).

---

## Phase 2: Upload and media pipeline (v0.4)

### Epic: Getting bytes in

#### OP-022 · Job queue and worker process

**Labels:** `phase:2` `type:feature` `area:pipeline` · **Size:** M · **Depends on:** OP-010

Per [03 section 9.5](./03-architecture.md#95-job-runner-rules).

**Acceptance criteria**
- [ ] Jobs are claimed with `FOR UPDATE SKIP LOCKED`, with priorities, leases, three retries with backoff, and a `failed` state holding the error.
- [ ] Killing a worker mid-job leads to the job being reclaimed after its lease.
- [ ] Each job runs its decoder in a subprocess with time and memory limits.
- [ ] Settings › Jobs shows queue depth, throughput and failures with "Retry" and "Retry all"; owners can pause the queue.

#### OP-023 · Resumable upload API with streaming encryption and dedupe

**Labels:** `phase:2` `type:feature` `area:upload` `area:crypto` `data-loss` · **Size:** L · **Depends on:** OP-018, OP-022

Per [03 section 9.1](./03-architecture.md#91-upload).

**Acceptance criteria**
- [ ] Create, put-part, complete, status and abort endpoints; parts of 8 MiB; a session survives for 7 days.
- [ ] The server hashes plaintext, encrypts and writes to the bucket as a stream; the original never touches the server's disk; memory per upload is bounded.
- [ ] A duplicate SHA-256 in the same library is rejected at completion and its object removed; `POST /uploads/check` lets the client skip known files.
- [ ] An interrupted upload resumes from the last complete part (test kills the connection mid-part).
- [ ] A 6 GB file uploads successfully in an integration test against MinIO.
- [ ] Abandoned sessions and their multipart uploads are cleaned up.

#### OP-024 · Upload UI: picker, drag-and-drop, folders, queue, resume

**Labels:** `phase:2` `type:feature` `area:upload` `area:web` `a11y` · **Size:** M · **Depends on:** OP-023 (can start against a mock)

**Acceptance criteria**
- [ ] Picker, full-window drop target and folder selection feed one queue; nested folders are traversed where the browser allows.
- [ ] The queue shows per-file and total progress, speed, time remaining, and uploaded / skipped / failed counts with reasons; it is announced through a throttled live region.
- [ ] Four files upload in parallel; cancel stops within 1 s; failed parts retry.
- [ ] After a reload, re-selecting the same files resumes without re-sending completed ones.
- [ ] Works on iOS Safari from the Photos picker and from Files; the platform limits are stated in the dialog.
- [ ] A "keep this tab open" note appears while the queue runs.

### Epic: Making sense of files

#### OP-025 · Metadata extraction and capture-date resolution

**Labels:** `phase:2` `type:feature` `area:pipeline` · **Size:** M · **Depends on:** OP-022

**Acceptance criteria**
- [ ] ExifTool runs as a long-lived subprocess and its JSON is stored in `Metadata` with a parser version.
- [ ] `takenAtLocal`, `tzOffsetMin`, `takenAtUtc` and `takenAtSource` follow the rules in [04 section 8](./04-browse-sort-filter.md#8-empty-and-edge-states), including video container dates.
- [ ] GPS, camera, lens, orientation, dimensions, duration and codec are extracted; cameras are normalized.
- [ ] The `place` stage assigns `placeId` from the bundled gazetteer ([07 section 5](./07-map-and-places.md#5-reverse-geocoding-on-the-server)).
- [ ] Fixtures: no EXIF, EXIF without timezone, future date, identical timestamps, sub-second ordering, a MOV with UTC creation time.

#### OP-026 · Thumbnails and previews: libvips, HEIC and AVIF, orientation, pHash

**Labels:** `phase:2` `type:feature` `area:media` `performance` · **Size:** M · **Depends on:** OP-022, OP-018

**Acceptance criteria**
- [ ] 256 px WebP thumbnails and 2048 px previews are produced with libvips and stored encrypted as derived objects.
- [ ] All 8 EXIF orientations render upright; width and height are stored after orientation.
- [ ] HEIC/HEIF and AVIF decode through libheif.
- [ ] A dominant color and a 64-bit dHash are stored per asset.
- [ ] ≥ 8 photos/s for 12 MP JPEGs on the reference server (measured in the performance job).
- [ ] A setting makes previews lazy.

#### OP-027 · RAW support

**Labels:** `phase:2` `type:feature` `area:media` · **Size:** M · **Depends on:** OP-026

**Acceptance criteria**
- [ ] The embedded JPEG preview is used when present and at least 1600 px; otherwise LibRaw develops the file with camera white balance.
- [ ] A fixture set covering at least CR2, CR3, NEF, ARW, RAF, ORF, RW2 and DNG produces thumbnails and previews.
- [ ] A RAW and a JPEG with the same base name and capture time are paired and shown as one item.
- [ ] An undecodable RAW is stored, flagged, and shown with a placeholder and reason.
- [ ] The RAW original downloads byte-identical to what was uploaded.

#### OP-028 · Video: probe, poster and proxy transcode

**Labels:** `phase:2` `type:feature` `area:media` · **Size:** L · **Depends on:** OP-026

**Acceptance criteria**
- [ ] `ffprobe` supplies duration, codecs, dimensions and rotation; a poster frame becomes the thumbnail and preview.
- [ ] A 720p H.264/AAC MP4 proxy with `faststart` is produced at lowest priority, at most one transcode at a time, and stored encrypted.
- [ ] `OPENPHOTOS_VIDEO_PROXY=off` disables transcoding.
- [ ] Fixtures: iPhone HEVC MOV, Android H.264 MP4, rotated video, variable frame rate, a file with no audio, a truncated file.
- [ ] A one-hour 1080p file transcodes within one hour on the reference server and within the job's memory limit.

#### OP-029 · Media delivery: decrypting streams, Range, caching

**Labels:** `phase:2` `type:feature` `area:media` `area:crypto` `performance` `security` · **Size:** M · **Depends on:** OP-018, OP-026

Per [03 section 6](./03-architecture.md#6-serving-bytes-signed-urls-versus-encryption).

**Acceptance criteria**
- [ ] `thumb`, `preview`, `original` and `video` endpoints check session and library ownership and stream decrypted bytes.
- [ ] `Range` requests on `original` and `video` return correct partial content; video seeking works in Chrome, Firefox and Safari.
- [ ] Thumbnails and previews are served `immutable` with versioned URLs.
- [ ] A local cache of thumbnail ciphertext with a size cap serves repeat requests without a bucket read; ≤ 30 ms server time when warm.
- [ ] No endpoint returns a bucket URL, a credential or a key.
- [ ] Sign-out offers to clear this device's cached images.

### Epic: The client on the server

#### OP-030 · Switch the client to the server library; live updates; migrate a 0.1.0 library

**Labels:** `phase:2` `type:feature` `area:web` `data-loss` · **Size:** L · **Depends on:** OP-020, OP-023, OP-029

**Acceptance criteria**
- [ ] The grid, favorites and viewer read from the API through a server-backed `LibraryStore`; no library data is written to `localStorage`.
- [ ] `/api/events` (SSE) notifies open clients of asset, job and album changes; a change on one device appears on another within 5 s.
- [ ] Edits send `If-Match` with the asset revision; a conflict refreshes and reports instead of overwriting silently.
- [ ] Items still processing show a placeholder tile that resolves on the thumbnail event; failures show "Could not read this file" with Retry and Download.
- [ ] If `localStorage['openphotos.library']` exists, the user is offered to upload its photos; the key is removed only after uploaded counts match; an end-to-end test seeded with a 0.1.0 library passes.

#### OP-031 · Trash, purge and storage meter

**Labels:** `phase:2` `type:feature` `area:web` `area:server` `data-loss` · **Size:** M · **Depends on:** OP-030

**Acceptance criteria**
- [ ] Remove sets `trashedAt` and shows "Moved to Trash · Undo"; `/trash` lists items with days remaining, Restore and Delete permanently.
- [ ] A daily job purges items older than 30 days, deleting database rows and every `StoredObject` from the bucket; a test lists the bucket to confirm.
- [ ] The sidebar and Settings show bytes stored by class and bucket traffic for the last 30 days, replacing the invented meter (`src/App.tsx:28`).
- [ ] A weekly job samples stored objects, verifies they exist and decrypt, and reports problems.

### Epic: Quality gates

#### OP-032 · Codec and decoder licence review

**Labels:** `phase:2` `type:research` `legal` `area:media` · **Size:** S · **Depends on:** OP-021

**Acceptance criteria**
- [x] The licenses of ExifTool, libvips, libheif, libde265, LibRaw, rawpy and the exact ffmpeg build in the image are recorded with sources. (`docs/design/codecs.md` section 9.3, from the `Image inventory` workflow's artifacts. ExifTool is not in the image yet; its licence is noted for when it is.)
- [x] The ffmpeg build configuration is captured in the image and in `THIRD_PARTY_NOTICES.md`. (`/usr/share/openphotos-native-components.txt` has the `configuration:` line; the notices carry it; the workflow stores the full `-buildconf`.)
- [x] The patent position on H.264, AAC and HEVC is described for operators in plain language, with the switch that disables proxies. (`docs/design/codecs.md` section 9.7 and the "Licences of bundled codecs" section of `docs/self-hosting.md`; the switch is `OPENPHOTOS_VIDEO_PROXY=off`. A VP9 proxy option is designed there but not built. Not legal advice.)
- [x] The related "verify" items in [09 section 4](./09-risks-and-open-questions.md#4-facts-flagged-verify) are closed. (The licence parts of the "Media tools" row are closed; ExifTool's ability to strip location from HEIC, AVIF, PNG and MP4/MOV is a technical check, not a licence one, and stays listed there.)

**Also done under this item:** a GPL and LGPL written offer of source in the image and the notices, CI checks that fail on a nonfree ffmpeg, a libheif encoder plugin or LibRaw with GPL packs, and `check-notices` now covers the Python dependencies and the offer text. Open legal questions for the owner: `docs/design/codecs.md` section 9.8.

#### OP-033 · Synthetic library generator and performance CI

**Labels:** `phase:2` `type:chore` `area:infra` `performance` · **Size:** M · **Depends on:** OP-022

**Acceptance criteria**
- [ ] A script creates libraries of 10k and 100k assets with realistic dates, places, cameras, aspect ratios, videos, RAW pairs, people and events, without real image bytes for the large set (tiny generated thumbnails).
- [ ] A CI job loads the 100k library and measures the budgets in [02 section 6.2](./02-product-requirements.md#62-performance-budgets) that exist so far.
- [ ] Results are stored per commit and a regression over 20% fails the job.

---

## Phase 3: Timeline, sorting and layouts (v0.5)

### Epic: Timeline

#### OP-034 · Timeline index endpoint and client layout worker

**Labels:** `phase:3` `type:feature` `area:timeline` `performance` · **Size:** M · **Depends on:** OP-030

Per [04 section 5.3](./04-browse-sort-filter.md#53-index-and-performance).

**Acceptance criteria**
- [ ] `POST /api/timeline/index` returns the ordered, filtered result as a compact columnar payload with an ETag; under 3 MB before compression at 100k.
- [ ] A Comlink worker computes justified rows and the group table from the index; no layout work on the main thread.
- [ ] Single-asset events patch the index; bulk changes refetch.
- [ ] Cold start to an interactive timeline meets the budget at 100k.

#### OP-035 · Virtualized justified timeline with grouping and scrubber

**Labels:** `phase:3` `type:feature` `area:timeline` `performance` `a11y` · **Size:** L · **Depends on:** OP-034

Per [04 section 3.2](./04-browse-sort-filter.md#32-timeline-justified-rows).

**Acceptance criteria**
- [ ] Justified rows replace CSS columns; reading order is chronological.
- [ ] Day, month and year grouping with sticky headers, place labels and "Select day"; changing mode keeps the anchor.
- [ ] Tiles show dominant-color placeholders, video duration and RAW badges; out-of-view thumbnail requests are cancelled.
- [ ] The scrubber shows years and month ticks, jumps within 100 ms, is a keyboard-operable `slider`, and reflects the filtered set.
- [ ] p95 frame time ≤ 16.7 ms while scrolling 100k on all three engines.

### Epic: Filters

#### OP-036 · Facet query engine on the server

**Labels:** `phase:3` `type:feature` `area:filters` `area:server` `performance` · **Size:** L · **Depends on:** OP-025

**Acceptance criteria**
- [ ] A filter object (the URL parameters of [04 section 6](./04-browse-sort-filter.md#6-url-state)) compiles to one SQL predicate used by timeline, facets, map, search and graph.
- [ ] `POST /api/facets` returns counts per value for every facet, each computed against the other facets; AND across facets, OR within, exclusion supported.
- [ ] Indexes exist for every facet; array columns for tags, people and albums use GIN.
- [ ] For 200 random filters on the synthetic library, each facet count equals the result count after selecting that value.
- [ ] ≤ 150 ms server time at 100k; if not, the bitmap fallback is implemented and documented.

#### OP-037 · Filter bar, chips, sort and URL state

**Labels:** `phase:3` `type:feature` `area:filters` `area:web` `a11y` · **Size:** L · **Depends on:** OP-036, OP-035

Per [04 sections 4 to 6](./04-browse-sort-filter.md#4-sort-options).

**Acceptance criteria**
- [ ] Facet popovers for Date, Place, Type, Tags (user tags), Camera and More; values with zero results are disabled.
- [ ] Chips for every active filter, with remove, exclude and "Clear all"; more than three values collapse.
- [ ] The sort menu offers every key in section 4; ties are stable.
- [ ] All state is in the URL; back/forward step through changes; 20 recorded URLs reproduce their view on a second device.
- [ ] The filter bar is a `toolbar`; popovers are keyboard operable; the result count is a polite live region.
- [ ] On small screens the facets collapse into one "Filters (n)" sheet.

### Epic: Views

#### OP-038 · View switcher, list view and bento grid

**Labels:** `phase:3` `type:feature` `area:views` `a11y` `performance` · **Size:** L · **Depends on:** OP-035, OP-037

Per [04 sections 3.1, 3.3 and 3.4](./04-browse-sort-filter.md#31-view-switcher).

**Acceptance criteria**
- [x] A five-option switcher (Timeline, List, Bento, Map, Graph); the last two are disabled with a tooltip until their phases ship.
- [ ] Switching keeps filters, sort, selection and the anchored item; the choice is in the URL and remembered per destination type on the server.
- [ ] List view: virtualized `grid` with the specified columns, sortable headers with `aria-sort`, column chooser, resizable columns, compact mode, and the two-line layout on small screens.
- [x] Bento: four tile sizes assigned by the deterministic rule, dense packing computed in the layout worker, month grouping, chronological DOM order.
- [x] The bento layout of 500 fixtures is identical across runs and engines at the same width.
- [x] Both views meet the scroll budget at 100k and pass axe.

Open: the per-destination choice is remembered in the browser, not on the server; the list has no Place column.

#### OP-039 · Modal viewer: zoom, video, RAW, info panel

**Labels:** `phase:3` `type:feature` `area:viewer` `a11y` · **Size:** L · **Depends on:** OP-006, OP-029

Per [04 section 3.5](./04-browse-sort-filter.md#35-modal-viewer).

**Acceptance criteria**
- [ ] Opens over any view through `open=<assetId>`; Back closes it; reload reopens it.
- [ ] Thumbnail first, then preview, then original on deep zoom; wheel, pinch, keyboard and double-tap zoom; pan while zoomed.
- [ ] Video plays the proxy with seeking and the specified keys; "Preparing video" state when the proxy is not ready.
- [ ] RAW badge, RAW/JPEG toggle for pairs, download of the original.
- [ ] Info panel with date and source, place, camera, tags, albums, file details and where the file is stored; facet values add filters.
- [ ] Filmstrip, neighbor preloading, swipe gestures with button equivalents; focus trap and restore.
- [ ] Works full-screen on small screens with the info panel as a bottom sheet.

#### OP-040 · Keyboard grid and accessible selection

**Labels:** `phase:3` `type:feature` `area:views` `a11y` · **Size:** M · **Depends on:** OP-035

Per [04 section 9](./04-browse-sort-filter.md#9-keyboard-model). Also fixes B19 and B20 in [01](./01-current-state.md).

**Acceptance criteria**
- [x] Roving tabindex `grid` with arrow, Home/End, PageUp/PageDown and group navigation; `F6` cycles regions.
- [x] Space, Shift+arrows, Shift+click and Ctrl/⌘+A select; the selection bar is a `toolbar` with a separate status text.
- [x] Single-key actions work, are disabled in text inputs, and can be turned off in Settings; `?` lists them.
- [x] Touch targets are at least 44 px.
- [x] Every action in the keyboard tables works without a pointer (end-to-end test).

Keys for features that do not exist yet are not bound: `G` then `E`/`R` (People, Graph), `T` (tags) and `F2` (captions). The single-key setting is kept per device.

### Epic: Organizing

#### OP-041 · Many-to-many albums

**Labels:** `phase:3` `type:feature` `area:albums` · **Size:** M · **Depends on:** OP-037

**Acceptance criteria**
- [x] Create, rename, delete; deleting never deletes photos and the confirmation says so.
- [x] Add to album from the selection bar, the viewer, or by dragging onto the sidebar entry (with a non-drag alternative).
- [ ] Album pages are the standard views filtered by `album=<id>` with a header; the Album entry appears in the More facet.
- [x] Cover defaults to the newest photo; manual order is supported inside an album.

Open: albums are filtered by an Album facet of their own (there is no More facet), and an album page has its own route.

#### OP-042 · Correct date and time (single and bulk)

**Labels:** `phase:3` `type:feature` `area:timeline` · **Size:** S · **Depends on:** OP-037

**Acceptance criteria**
- [ ] "Adjust date and time" shifts a selection by hours or days, or sets one photo and shifts the rest by the same delta, with a before/after preview.
- [ ] `takenAtSource` becomes `user`; "Reset to original" restores the extracted value.
- [ ] A "Date uncertain" entry in More lists the affected photos.

#### OP-043 · Safari and iOS conformance pass

**Labels:** `phase:3` `type:chore` `area:web` `a11y` · **Size:** M · **Depends on:** OP-038, OP-039

Full support is promised for Safari 17+ on macOS and iOS ([11 Q5](./11-decisions.md)).

**Acceptance criteria**
- [ ] A written checklist covering sign-in (password and passkey), upload from Photos and Files, every view, the viewer, video, selection, albums and trash is run on iOS Safari, iPadOS Safari and macOS Safari.
- [ ] Every difference from desktop Chrome is fixed or filed as a bug with a milestone; none is documented as "not supported".
- [ ] VoiceOver passes on the timeline, list view and viewer.
- [ ] The platform limits listed in [02 section 6.6](./02-product-requirements.md#66-browser-support) are verified and their wording corrected.

Done in Playwright's WebKit at iPhone size (`e2e/ios.spec.ts`): Share with a second tap for large files, no zoom on focusing a field, controls clear of the notch and home indicator, a video picked again after a reload resumes. Open: everything below needs a real device, and so do macOS Safari, iPadOS and VoiceOver.

Five minutes on an iPhone:

1. Sign in with the password, then add a passkey and sign in with it.
2. Open an album invite from the email app. It opens a form, and after it the album.
3. Tap **Upload**, **Upload files**, **Photo Library**; pick an HEIC photo, a Live Photo and a video of a few minutes. All three arrive; note what the Live Photo became and the dates shown.
4. While a long video uploads, lock the phone for a minute, unlock. It goes on. Then switch to another app until Safari reloads the page (or close the tab), pick the same video: it resumes, not from zero.
5. Scroll the timeline fast, drag the date scrubber, long-press a photo to select.
6. Open a photo (swipe, pinch) and a video (plays in the page, with sound). Turn the phone sideways: no button under the notch.
7. **Share**, **Save Image** on a photo and **Save Video** on a large video: both appear in Photos.
8. Tap the search field: the page does not zoom.

---

## Phase 4: Map and places (v0.6)

#### OP-044 · Tile serving: bundled world archive, bucket extracts, range proxy

**Labels:** `phase:4` `type:feature` `area:map` `area:server` `privacy` · **Size:** M · **Depends on:** OP-013

Per [07 section 4.2](./07-map-and-places.md#42-where-the-tiles-come-from).

**Acceptance criteria**
- [ ] The server image contains a z0–6 world PMTiles archive, glyphs and sprites, and serves them with `Range` support.
- [ ] Owners can add an extract by bounding box or country (worker downloads with `pmtiles extract` after a dialog naming the host) or by uploading a `.pmtiles` file; it is stored under `tiles/` in the bucket.
- [ ] Tile requests resolve to the most detailed covering archive; bucket ranges are proxied and cached locally with an LRU cap.
- [ ] `OPENPHOTOS_TILES_DIR` serves extracts from local disk instead.
- [ ] The CSP `connect-src` stays `'self'`; there is no external tile setting.

#### OP-045 · Map route: points, clusters, heatmap, time slider, strip

**Labels:** `phase:4` `type:feature` `area:map` `a11y` `performance` · **Size:** L · **Depends on:** OP-044, OP-037

Per [07 section 2](./07-map-and-places.md#2-map-view).

**Acceptance criteria**
- [ ] `/map` shares filter state with the other views; map position is in the URL.
- [ ] `POST /api/map/points` returns a compact binary payload; `supercluster` runs in the layout worker.
- [ ] Clusters, thumbnail markers, stacks, hover text, lasso and "Select all in view" behave as specified.
- [ ] Heatmap toggle and the two-handle time slider with histogram, Play (off under reduced motion) and keyboard support.
- [ ] The strip lists the selected cluster or viewport and opens the modal viewer.
- [ ] Keyboard and screen-reader path through the hidden cluster list.
- [ ] The performance table in [07 section 9](./07-map-and-places.md#9-performance-targets) passes; no third-party host is contacted.

#### OP-046 · Place search, places list and place pages

**Labels:** `phase:4` `type:feature` `area:map` · **Size:** M · **Depends on:** OP-025, OP-037

**Acceptance criteria**
- [x] `/places` lists places by country and region with counts, date ranges and sorting; the first row is "No location".
- [x] `/places/:id` shows header, mini map, visits, the standard views and nearby places; region and country pages work the same way.
- [x] `GET /api/places/search` searches the gazetteer; the Place facet shows names as a Country › Region › City tree.
- [x] Users can rename a place for themselves and define personal places.
- [x] GeoNames attribution appears on place pages and in About.

#### OP-047 · Set location for photos without GPS

**Labels:** `phase:4` `type:feature` `area:map` · **Size:** M · **Depends on:** OP-045, OP-046

Per [07 section 6](./07-map-and-places.md#6-photos-without-location).

**Acceptance criteria**
- [x] "Set location" for one or many: gazetteer search, pin on the map, "Same as…" suggestions, exact coordinates.
- [x] Writes `gps.source = 'user'`; the original file is untouched; "Remove" and "Reset to original" work.
- [x] The "No location" view groups by day with a one-click suggestion per day.
- [x] Locations are never assigned without a user action.

---

## Phase 5: Tagging and search (v0.7)

#### OP-048 · Model registry and embedding stage

**Labels:** `phase:5` `type:feature` `area:ml` `area:server` · **Size:** L · **Depends on:** OP-022, OP-026

Per [03 section 10](./03-architecture.md#10-models-on-the-server) and [05 section 8](./05-classification-and-search.md#8-turning-smart-search-on).

**Acceptance criteria**
- [ ] `manifest.json` lists each model with files, sizes, SHA-256, license and source; a file with a wrong hash is refused.
- [ ] The owner switch shows size, source host, a time estimate from a warm-up run and a bucket-traffic estimate; the worker downloads with progress and resume; `openphotos models import` works offline.
- [ ] With the switch off no model is fetched and no embedding exists (test).
- [ ] The `embed` stage writes `halfvec(768)` vectors with `modelVersion`; an HNSW index exists; panoramas and videos use multiple crops or frames.
- [ ] CPU and CUDA providers both work; golden vectors agree at cosine ≥ 0.995.
- [ ] A model upgrade re-indexes in the background and switches over only when complete.

#### OP-049 · Public evaluation sets, benchmark harness and model decision

**Labels:** `phase:5` `type:research` `area:ml` `legal` · **Size:** M · **Depends on:** OP-048

Per [05 sections 2.2 and 7](./05-classification-and-search.md#22-benchmark).

**Acceptance criteria**
- [ ] The terms of every dataset used are read, summarized and recorded; a dataset with unsuitable terms is dropped and replaced.
- [ ] `openphotos eval tags` and `openphotos eval retrieval` download the datasets to a local cache and print the tables; nothing from a dataset is committed.
- [ ] A CC0/CC BY smoke set with per-image attribution is in the repository and runs in CI.
- [ ] The benchmark table for the candidate models is committed and the choice is recorded in an ADR.
- [ ] Throughput and memory are measured on the reference CPU, an arm64 board and one GPU.

#### OP-050 · Zero-shot tagging and type detection

**Labels:** `phase:5` `type:feature` `area:ml` · **Size:** M · **Depends on:** OP-048, OP-049

**Acceptance criteria**
- [ ] `labels.json` holds the starter taxonomy with prompts, groups, exclusive sets and per-label thresholds calibrated on the public set.
- [ ] The `tag` stage writes at most 8 suggestions per asset with scores and `modelVersion`.
- [ ] Screenshot and document detection combines the non-model signals with the model score; the signal-only path runs with smart search off.
- [ ] No taxonomy label describes a person's attributes (reviewed and recorded).
- [ ] Targets in [05 section 7.2](./05-classification-and-search.md#72-metrics-and-targets) are met or the shortfall and the action taken are recorded.

#### OP-051 · Tag suggestion UX and correction loop

**Labels:** `phase:5` `type:feature` `area:ml` `area:web` `a11y` · **Size:** M · **Depends on:** OP-050, OP-037

**Acceptance criteria**
- [ ] Suggested and accepted tags look different; Accept and Not this are one action each, by pointer and keyboard.
- [ ] A rejected tag never returns for that photo after a re-index (test).
- [ ] The Tags page lists tags with counts and a "Review suggestions" flow (`Y`, `N`, `→`).
- [ ] The Tags facet includes automatic tags with the "Include suggested" option; Type gains Screenshot and Document.
- [ ] Per-label threshold tuning and muting follow [05 section 5](./05-classification-and-search.md#5-correction-loop).
- [ ] "Export tag feedback" writes the aggregate JSON with no images or file names.

#### OP-052 · Query parser and semantic search

**Labels:** `phase:5` `type:feature` `area:search` · **Size:** L · **Depends on:** OP-048, OP-037

Per [04 section 7](./04-browse-sort-filter.md#7-natural-language-query-parsing) and [05 section 6](./05-classification-and-search.md#6-search).

**Acceptance criteria**
- [ ] `parse(text, context)` is a pure function with a table of 60 example queries; chips appear as the user types and each can be returned to free text.
- [ ] `GET /api/search/vocab` supplies names for people, places, albums, cameras and tags.
- [ ] `POST /api/search` encodes the text, applies the facet predicate, and returns ranked results with exact matches first, a similarity floor and "Weaker matches".
- [ ] Filtered vector search returns complete results for selective filters (iterative scan or exact fallback), verified against brute force on the synthetic library.
- [ ] Search text is absent from access logs and is not stored.
- [ ] "More like this" works from the viewer.
- [ ] Latency budgets at 10k and 100k are met.

---

## Phase 6: Faces, experimental (v0.8)

#### OP-053 · Experimental switch, warning, delete-all, server flag and operator note

**Labels:** `phase:6` `type:feature` `area:faces` `privacy` `legal` · **Size:** M · **Depends on:** OP-022

Per [06 sections 5 to 7](./06-faces-and-people.md#5-experimental-opt-in). There is no legal-review gate ([11 Q4](./11-decisions.md)).

**Acceptance criteria**
- [ ] Face grouping is off after install; an owner enables it for the instance and each user enables it for their library, both behind the warning text with an unticked checkbox.
- [ ] With it off there are zero `Face` rows, zero `facecrop` objects and no face jobs (test).
- [ ] `OPENPHOTOS_FACES=off` removes the switches, pages and routes.
- [ ] "Delete all face data" removes rows, vectors, crop objects, jobs and person graph edges in one confirmed action, reports counts, and states what backups and bucket versioning still hold; an option deletes existing backups and takes a fresh one.
- [ ] Turning the feature off offers the same deletion.
- [ ] The "Operator responsibilities: face grouping" page exists in the self-hosting guide and is linked from the owner's switch.
- [ ] The README and release notes say the feature is experimental and has not been legally reviewed.

#### OP-054 · Face detection and embedding stages

**Labels:** `phase:6` `type:feature` `area:faces` `area:ml` · **Size:** M · **Depends on:** OP-053, OP-048

**Acceptance criteria**
- [ ] YuNet detection on the preview with the keep rule; quality score per face; three sampled frames for video.
- [ ] Alignment to 112 × 112 and SFace embedding stored as `vector(128)` with an HNSW index; an encrypted crop object per kept face.
- [ ] License files for the exact model files are in the image and the notices; training-data provenance is recorded.
- [ ] Enabling faces together with smart search reads each preview once.
- [ ] ≥ 6 photos/s on the reference CPU.

#### OP-055 · Clustering and incremental assignment

**Labels:** `phase:6` `type:feature` `area:faces` `area:ml` · **Size:** L · **Depends on:** OP-054

Per [06 section 2.4](./06-faces-and-people.md#24-clustering-and-assignment).

**Acceptance criteria**
- [ ] New faces are assigned to a person only above `T_assign` with the margin rule and no `CannotLink`.
- [ ] HDBSCAN runs on the unassigned pool only, as a low-priority job; clusters under 3 faces stay in the pool.
- [ ] User assignments, merges and `CannotLink` rows are never overridden (property tests with synthetic vectors).
- [ ] People are never compared across libraries (test with two users uploading the same faces).
- [ ] Thresholds live in the model manifest with the evaluation date.

#### OP-056 · People UI: name, merge, split, hide, not this person

**Labels:** `phase:6` `type:feature` `area:faces` `area:web` `a11y` · **Size:** L · **Depends on:** OP-055, OP-039

Per [06 section 4](./06-faces-and-people.md#4-people-ui).

**Acceptance criteria**
- [ ] People grid with tabs People, Suggestions and Hidden, and an "Experimental" label.
- [ ] Person page with inline rename, Merge, Change cover, Hide, Remove, and "Review faces".
- [ ] Every action in the table in section 4.2 has the stated effect on data; merge has a 10 s undo.
- [ ] The viewer shows face chips and optional boxes; a missed face can be added by drawing a box.
- [ ] Suggestions queue with `Y`, `N`, `→`; merge is two clicks; a split is never undone by re-clustering.
- [ ] Face thumbnails have meaningful `alt` text; the screens pass axe.

#### OP-057 · People facet and public-dataset evaluation

**Labels:** `phase:6` `type:feature` `type:research` `area:faces` `area:filters` · **Size:** M · **Depends on:** OP-056, OP-037

**Acceptance criteria**
- [ ] The People facet supports several people with "Any of" and "All together", and "No people"; hidden people are excluded.
- [ ] `openphotos eval faces` runs detection, verification and clustering on the public sets in [06 section 8.1](./06-faces-and-people.md#81-data); dataset terms are recorded first.
- [ ] Results against the targets in [06 section 8.2](./06-faces-and-people.md#82-metrics-and-targets) are published in `docs/eval/` whether met or not, with the stated limits of benchmark data.
- [ ] Thresholds are set from the measured curves and committed.
- [ ] CI runs the detection fixtures and the synthetic clustering test.

---

## Phase 7: Graph view (v0.9)

#### OP-058 · Events and graph aggregation endpoints

**Labels:** `phase:7` `type:feature` `area:graph` `area:server` `performance` · **Size:** L · **Depends on:** OP-036, OP-046

Per [12 sections 2.2, 3 and 7](./12-graph-view.md#22-events).

**Paused** (2026-12-23), and with it OP-059 to OP-061. Without places and people the graph has nothing to connect: it shows days and the sessions within them, which the timeline shows better. In a small made-up library without either, 17 nodes had 10 links between them and fell apart into 7 pieces. Similar photos do not help: they link photos taken within two minutes, or near-identical copies, so hardly ever two events.

**Worthwhile when** the library has places (the same made-up library with four places: 33 links, one piece) or people (with three people: 45 links, one piece). So take it up after faces (Phase 6), or once most photos have a place. Until then the view switcher does not list it.

**What is there:** a prototype of the aggregation with tests, `server/src/openphotos/library/graph.py` on the branch `feat/graph-endpoint` (not merged). It computes everything for each request, with one endpoint `POST /api/graph` that takes the usual filters: no `Event` or `GraphEdge` table, no `event` stage and no migration, which replaces the first two criteria below. A node that is on 90 % of the photos or more (the only camera, the home town) is listed beside the graph, since it would connect everything.

**Acceptance criteria**
- [ ] The `event` stage segments assets by the stated rules and recomputes the affected span when dates or locations change; fixtures with known trips produce the expected events.
- [ ] `GraphEdge` is maintained incrementally; the unfiltered overview reads it; filtered requests compute aggregates under the shared facet predicate.
- [ ] `overview`, `neighbors`, `edge-photos` and `table` endpoints enforce node and edge budgets, apply the pruning rules, and return remainder counts.
- [ ] Hidden people never appear; with faces off no person node or edge is computed.
- [ ] Server-time budgets in [12 section 8](./12-graph-view.md#8-performance-limits) are met on the 100k synthetic library.
- [ ] For 100 random edges, `count` equals the timeline result count for the same pair.

#### OP-059 · Graph canvas: rendering, layout worker, styles

**Labels:** `phase:7` `type:feature` `area:graph` `area:web` `performance` · **Size:** L · **Depends on:** OP-058

Per [12 section 6](./12-graph-view.md#6-layout-and-rendering).

**Acceptance criteria**
- [ ] The "verify" items for sigma.js and graphology are checked and recorded before the dependency is added; the fallback is named if any fail.
- [ ] `/graph` renders nodes by type with distinct shapes, cover images and labels from the existing tokens, in light and dark.
- [ ] ForceAtlas2 runs in a worker with seeded positions and a fixed iteration count; two loads give positions equal within 1 px.
- [ ] Persisting nodes keep their positions across graph changes; no animation under reduced motion.
- [ ] Frame-time, layout-time, bundle and memory budgets are met at the hard caps.
- [ ] A lost WebGL context switches to the Table tab.

#### OP-060 · Graph interaction: focus, expand, filter, open viewer

**Labels:** `phase:7` `type:feature` `area:graph` `area:web` · **Size:** L · **Depends on:** OP-059, OP-039

Per [12 sections 4 and 5](./12-graph-view.md#4-summarising-large-graphs).

**Acceptance criteria**
- [ ] Overview, Focus and Photos levels with the stated budgets; remainder nodes for anything cut.
- [ ] Select, focus, expand neighbours, expand to photos, open as photos, add as filter, pin, select edge and rename event all work by pointer.
- [ ] Type toggles, the Detail slider and the time slider update the graph; the filter bar and chips are the shared components.
- [ ] `focus`, `expand`, `types`, `detail` and `tab` are in the URL; Back steps through focus changes.
- [ ] Photo nodes open the modal viewer over the graph and return focus on close.
- [ ] "Show in graph" exists on person pages, place pages and in the viewer; the Graph option in the view switcher is enabled.
- [ ] The edge states in [12 section 10](./12-graph-view.md#10-edge-states) are implemented.

#### OP-061 · Graph accessibility: connections table, keyboard model, performance tests

**Labels:** `phase:7` `type:feature` `area:graph` `a11y` `performance` · **Size:** M · **Depends on:** OP-060

Per [12 section 9](./12-graph-view.md#9-accessibility-fallback).

**Acceptance criteria**
- [ ] The Table tab presents the same nodes and edges as a sortable, pageable `<table>` with a caption, and offers Focus, Open photos, Filter by this, Show more and Expand.
- [ ] The table is the default when WebGL is unavailable.
- [ ] On the canvas, arrow keys move between nodes, `Tab` cycles edges, and every key in the action table works; focus changes are announced.
- [ ] axe passes on both tabs; manual NVDA and VoiceOver passes are recorded.
- [ ] The acceptance criteria in [12 section 11](./12-graph-view.md#11-acceptance-criteria) run in CI where automatable.
- [ ] A usability pass with three people, with faces off, is written up.

---

## Phase 8: Sharing, export and polish (v1.0)

### Epic: Sharing

#### OP-062 · ~~Share links with expiry, password and revocation~~ (dropped)

**Dropped** by owner decision [11 Q20](./11-decisions.md) (2026-12-21): everyone needs an account to see anything, so there are no public links. Its replacement, sharing an entire album with a person by email (existing account or an invite that creates one), is built in the first usable milestone as SHR-5.

#### OP-063 · Remove location and metadata on share and export

**Labels:** `phase:8` `type:feature` `area:share` `area:export` `privacy` · **Size:** M · **Depends on:** OP-064

Per [07 section 8](./07-map-and-places.md#8-privacy).

**Acceptance criteria**
- [x] "Remove location" (default on for sharing) serves files without GPS tags; a shared JPEG has no GPS tags and identical compressed image data. Built without ExifTool: the server overwrites the location while it streams the file (server/README.md, "Location in shared albums").
- [x] Formats where stripping is not safe produce a warning and an explicit choice.
- [ ] "Remove all metadata" keeps only orientation and color profile.
- [ ] Private zones force location removal for photos inside them.
- [ ] The share dialog lists what is included and removed; sharing a photo typed "ID or card" or "document" shows a caution.

### Epic: Getting out

#### OP-064 · Export and re-import with sidecars (round trip)

**Labels:** `phase:8` `type:feature` `area:export` `data-loss` · **Size:** L · **Depends on:** OP-041, OP-029

**Acceptance criteria**
- [x] The server streams a ZIP64 archive of decrypted, unmodified originals with a JSON sidecar and an XMP sidecar per asset and album manifests; memory stays flat for a 20 GB export (server/README.md, "Export").
- [x] Exports can be of everything, a selection or an album, and are resumable or split into parts.
- [ ] People names and face regions are included only when ticked; embeddings never.
- [x] "Import an OpenPhotos export" and "Import a folder" read sidecars through the normal upload path (server/README.md, "Import").
- [ ] Export → erase → import reproduces counts, albums, favorites, dates, locations and user tags (automated). Done for everything that exists; user tags do not yet (`server/tests/uploads/test_import_roundtrip.py`, `e2e-stack/tests/journey.spec.ts`).
- [x] The streaming ZIP library's license and ZIP64 support are verified. No library: the server's own writer (`sharing/zipstream.py`), tested against Python's `zipfile` and Info-ZIP, past 4 GiB.

#### OP-065 · Bucket recovery tool

**Labels:** `phase:8` `type:feature` `area:crypto` `area:export` `data-loss` · **Size:** M · **Depends on:** OP-019

**Acceptance criteria**
- [x] `openphotos recover --out <dir>` needs only bucket credentials and the master key, reads `keys/` and each object header, and writes decrypted originals.
- [x] If a database backup is present it is used to restore file names and folder-by-date structure; otherwise files are named by hash with an extension from content sniffing.
- [x] It runs from the published image with no database container.
- [x] An automated test recovers a seeded bucket and compares hashes.
- [x] The object format is documented well enough that a third party could write the same tool.

### Epic: Polish

#### OP-066 · Smart albums and near-duplicate review

**Labels:** `phase:8` `type:feature` `area:albums` `area:search` · **Size:** M · **Depends on:** OP-041, OP-026

**Acceptance criteria**
- [x] "Save as smart album" stores the current filter; the album updates as matching photos arrive.
- [x] `/duplicates` groups near-duplicates by pHash distance (and embedding similarity when smart search is on) with a side-by-side compare (server/README.md, "Similar photos").
- [x] Nothing is removed automatically; "Keep best, trash others" is an explicit action that goes to Trash.

#### OP-067 · Re-key library and key rotation UI

**Labels:** `phase:8` `type:feature` `area:crypto` `security` · **Size:** M · **Depends on:** OP-019, OP-022

In two parts: rotating the master key, and giving a library a new key. The second is **designed, parked; build when needed**: [library-rekey.md](../design/library-rekey.md).

**Acceptance criteria**
- [ ] Settings › Keys offers "Rotate master key" and "Re-key library", each explaining when it is the right one.
- [ ] Re-key shows object count, bytes, estimated time and bucket traffic before starting, runs as a resumable background job, and keeps the library usable.
- [ ] After completion no object is readable with the old library key (test) and every object decrypts with the new one.
- [ ] Both actions are in the audit log and produce a new recovery kit where relevant.

#### OP-068 · Release hardening: security review, upgrade tests, app shell, docs, demo

**Labels:** `phase:8` `type:chore` `area:deploy` `security` `area:web` · **Size:** L · **Depends on:** all Phase 8 issues

**Acceptance criteria**
- [ ] An external security review covers authentication, sessions, album sharing and invites, media endpoints, the decoder sandbox and the key lifecycle; high and critical findings are fixed.
- [ ] Upgrade tests pass from every earlier release to v1.0 with data intact. (Until there are releases: from earlier schema versions, `server/tests/upgrade`, in CI on Postgres 16, 17 and 18.)
- [ ] The web app is installable on every supported platform and shows a clear offline state.
- [ ] The self-hosting guide, the operator pages, the storage-provider list and the encryption document are current.
- [ ] A static demo with CC0 sample photos and a mocked API is published.
- [ ] Every success metric in [02 section 7](./02-product-requirements.md#7-success-metrics) has a recorded result.

---

## Later (after v1.0)

#### OP-069 · Design document for a mode where keys stay on devices

**Labels:** `phase:later` `type:research` `area:crypto` · **Size:** M · **Depends on:** OP-068

True end-to-end encryption is a possible later mode ([11 Q3](./11-decisions.md)). It would disable server ML and search for libraries that use it.

**Acceptance criteria**
- [ ] The document states what the server could no longer do and what the client would have to do instead.
- [ ] Key generation, device enrollment, recovery and sharing are specified using standard primitives only.
- [ ] The migration path from a server-keyed library is described with its cost.
- [ ] The owner records a go or no-go in [11](./11-decisions.md).

#### OP-070 · OCR for screenshots and documents

**Labels:** `phase:later` `type:feature` `area:ml` `area:search` · **Size:** M · **Depends on:** OP-050

Per [05 section 9](./05-classification-and-search.md#9-ocr-later).

**Acceptance criteria**
- [x] It has its own owner switch, off by default. Instead of only on assets typed Screenshot or Document (types do not exist yet) it runs on every photo: finding out that there is no text takes about half a second ([search-and-people, section 10](../design/search-and-people.md#10-text-in-photos)).
- [x] Matched in search as "Text in photo", for the owner of the photo only. The text is stored encrypted, without a full-text index.
- [x] Recognized text is excluded from exports by default and deleted by one switch.
- [x] Word-level recall ≥ 0.85 on a 50-screenshot fixture set: 0.99, checked in the CI job "ML models".

#### OP-071 · Replace the system key

**Labels:** `phase:later` `type:feature` `area:crypto` `security` · **Size:** S · **Depends on:** OP-067

The system key encrypts the database backups. A master-key rotation wraps it again and does not replace it, so someone who had the old kit and the bucket can still read later backups if they kept a copy of that key. Settings › Keys says so.

**Acceptance criteria**
- [ ] The owner can create a new version of the system key; new backups use it, with a copy in the bucket that is read back first.
- [ ] Older backups stay readable until they expire. The old version is retired only when no backup uses it.
- [ ] `openphotos backup restore` and `openphotos recover` work with backups under either version (test).

#### OP-072 · Bring files the database does not know back into a library

**Labels:** `phase:later` `type:feature` `area:storage` `area:web` · **Size:** M · **Depends on:** OP-021, OP-031

An original in the bucket without a row is never deleted, only counted in **Admin > Storage**. It is a photo that a restored database has forgotten, or left over from an upload that was cut off. "Bring them back" makes them photos again. Deleting them is still to be done.

**Acceptance criteria**
- [x] The owner sees how many there are, and starts everything: nothing happens by itself. No pictures, names or libraries: they can be other people's photos.
- [x] "Bring them back" checks the file with its library's key and hash, creates its rows and derivatives, and does not upload or copy it. A file the library already has is reported as a second copy.
- [ ] "Delete" needs a confirmation with the number and the size, and is refused while the database looks like an older copy.
- [x] An upload whose file was finished but never recorded is checked and added in the same way.

---

## Index

| Phase | Issues | Count | Effort |
|---|---|---|---|
| 0 Foundation | OP-001 to OP-009 | 9 | 4 weeks |
| 1 Server core | OP-010 to OP-021 | 12 | 10 weeks |
| 2 Upload and media pipeline | OP-022 to OP-033 | 12 | 8 weeks |
| 3 Timeline, sorting and layouts | OP-034 to OP-043 | 10 | 8 weeks |
| 4 Map and places | OP-044 to OP-047 | 4 | 3 weeks |
| 5 Tagging and search | OP-048 to OP-052 | 5 | 4 weeks |
| 6 Faces (experimental) | OP-053 to OP-057 | 5 | 4 weeks |
| 7 Graph view | OP-058 to OP-061 | 4 | 4 weeks |
| 8 Sharing, export and polish | OP-062 to OP-068 | 7 | 6 weeks |
| Later | OP-069 to OP-072 | 4 | not scheduled |
| **Total to v1.0** | OP-001 to OP-068 | **68** | **51 weeks** |

Where the audit items in [01](./01-current-state.md) are fixed:

| Audit item | Issue |
|---|---|
| B1 storage | OP-023, OP-026, OP-029, OP-030 |
| B2 albums | OP-007 (interim), OP-041 |
| B3 dates, timeline, sorting | OP-025, OP-035, OP-037 |
| B4 EXIF | OP-025 |
| B5 share | OP-007 (file share), album sharing by email (SHR-5; OP-062 dropped) |
| B6 trash | OP-031 |
| B7 upload count | OP-007 |
| B8 search shortcut | OP-007 |
| B9 viewer keyboard and focus | OP-006, OP-039 |
| B10 storage meter | OP-031 |
| B11 Google Fonts | OP-003 |
| B12 license | OP-004 |
| B13 upload breadth | OP-023, OP-024, OP-026 to OP-028, OP-064 |
| B14 platform features | OP-001, OP-005, OP-008, OP-010, OP-068 |
| B15 single component | OP-001, OP-002 |
| B16 small-screen navigation | OP-005 |
| B17 stale favorite label | OP-006 |
| B18 re-selecting files | OP-007 |
| B19 touch targets, B20 selection bar live region | OP-040 |
| B21 copy | OP-007 |
