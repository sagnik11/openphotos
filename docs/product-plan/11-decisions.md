# 11. Owner decisions (2026-12-20)

Back to [index](./README.md). These answers come from the repo owner (sagnik11) and override the recommended defaults in [09](./09-risks-and-open-questions.md#2-open-questions-for-the-owner) where they differ. Docs 02–10 were revised on 2026-12-20 to match, and [12-graph-view.md](./12-graph-view.md) was added; if any disagreement remains, this file wins.

| # | Question | Decision | Differs from plan default? |
|---|---|---|---|
| Q1 | v1.0 scope | **Full sync in v1.0.** The self-hosted server tier (originally Phase 6) is part of v1.0 and comes before faces. | Yes: v1.0 was browser-only |
| Q2 | Hosted service | **Self-host only.** No project-run accounts; a static demo is fine. | No |
| Q3 / storage | Where originals live | **Bring-your-own cloud storage.** Users connect the bucket of their choice: AWS S3, Google Cloud Storage, and other S3-compatible stores (MinIO, R2, Backblaze B2, etc.). | Yes: was OPFS/IndexedDB in the browser, S3 only in Tier B |
| Q3 | Where ML and sync run | **Self-hosted server** (FastAPI + Postgres/pgvector) runs ML, search and sync, and reads and writes the user's bucket. | Yes: server is now required, not optional |
| Q3 | Encryption | **Encrypt at rest, server holds keys.** Objects are encrypted before they reach the bucket, so the cloud provider can't read them; the self-hosted server holds the keys and decrypts in memory for ML and serving. Not E2EE, and docs and UI must not call it E2EE. True E2EE stays a possible later mode. | Yes |
| Q4 | Faces | **Experimental opt-in, shipped early.** Behind an "Experimental" toggle with a plain warning, off by default. No legal review gate before release. | Yes: plan gated release on counsel |
| Q5 | Browsers | **All modern browsers fully supported:** Chrome, Edge, Firefox, Safari 17+ including iOS. | Yes: Safari was core-only |
| Q6 | Browser ML models | **Server-only ML.** No models downloaded to the browser. Tagging, search and faces need the server. | Yes: plan had on-device ML |
| Q7 | RAW and video | **Both in v1.0.** RAW decoding and video storage/playback/thumbnails. | Yes: plan deferred both |
| Q8 | Languages | English at v1.0, i18n pipeline in place, community translations welcome. | No |
| Q9 | Terminology | "Upload" is now accurate for sending photos to the user's bucket via the server. Reserve "import" for bringing in from a local folder or another service. | Changed by Q3 |
| Q11 | Evaluation data | **Public datasets only.** No private labeled set from the owner. Choose openly licensed benchmarks for tagging, retrieval and faces. | Yes |
| Q14 | Map tiles | **Self-hosted on the server.** PMTiles served from the user's bucket: low-detail world by default, regional or planet extracts as optional downloads. No third-party tile requests. | No (moved from static asset to server) |
| Q15 | Contribution terms | **DCO sign-off**, no CLA. | No |
| Q17 | Layouts | **Several views:** justified-row timeline, list view, bento grid, viewer opening in a modal, plus a new **graph view** showing photos connected by date, location and people. Masonry is not required. | Yes: list, bento and graph are new scope |
| Q18 | Design system | Keep the existing palette, Manrope and soft utility tone; new screens follow it. | No |
| Q20 | Sharing (decided 2026-12-21) | **Everyone needs an account to see anything.** Whole albums are shared with a person by email address. If the email has no account, the share is held and the person gets an invite link that only lets them create an account with that email; the album appears once they sign in. **Public share links (viewing without an account) are dropped** from the plan, OP-062 included. Shared albums (SHR-5) move up from P1 to the first usable milestone. | Yes: plan had public `/s/:token` links in Phase 8 and member album sharing after v1.0 |
| Q21 | Hosting (decided 2026-12-22) | **Cloudflare-native.** Production runs entirely on Cloudflare: an edge Worker (static app, routing, headers), Containers for auth, api and worker, and **PlanetScale Postgres billed through Cloudflare** (direct connections, keeping LISTEN/NOTIFY). The bucket stays the user's choice (R2 default, S3, GCS). Docker Compose stays as the dev and CI stack. Cloudflare runs the decrypting code and holds the master key as a secret, which the owner accepts. Plan: [design/cloudflare-native.md](../design/cloudflare-native.md). | Yes: production was a self-hosted Compose stack on a VPS |
| Q19b | Authentication implementation (decided 2026-12-21) | **Better Auth in a small Node auth service** (`auth/`) that shares the server's Postgres, replacing the Python auth from OP-011. It owns sign-in, sessions, setup, invites, roles and passkeys under `/api/auth/*`; FastAPI validates its signed session cookie against the shared database. Alembic stays the only schema owner. The deployment becomes four services, web client (static), auth, api + worker and db, plus the user's bucket, behind one origin. | Yes: 03 section 7 planned auth inside FastAPI (`argon2-cffi`, `py_webauthn`) |

Not asked, so the defaults in [09](./09-risks-and-open-questions.md) stand: Q10 (model hosting is now a server concern), Q12 (budget for counsel and crypto review), Q13 (linked folders, now largely moot), Q16 (jurisdictions).

## Consequences to carry into the revision

1. **Architecture flips to server-first.** The browser becomes a client of the self-hosted server. The default "no account, no server" Tier A is gone. That changes README principle 1 ("A feature should not require a cloud account when a local solution works"), which needs rewording around "your server, your bucket".
2. **Storage adapters.** A storage interface with S3-compatible and GCS adapters, credentials held only on the server, presigned URLs for direct upload and download, and encryption before upload (per-object data keys wrapped by a server master key; envelope design to be written down and reviewed).
3. **Encryption at rest vs ML.** Thumbnails, embeddings and the database also hold sensitive data. Decide whether derived data in the bucket is encrypted too (recommended: yes) and how the Postgres volume is protected.
4. **Roadmap reorder.** Foundation → server, auth and storage adapters → upload, EXIF, thumbnails and video/RAW pipeline → timeline, sorting and layouts → map → tagging and search → faces (experimental) → graph view. Video and RAW add transcoding (ffmpeg) and RAW decoding (libraw or similar) to the server worker; verify licenses.
5. **Faces without legal review.** The project ships the code; people who self-host and switch it on take on the obligations. The warning text, one-action deletion and export exclusion from [06](./06-faces-and-people.md) still apply. Recommend a short "operator responsibilities" note in the self-hosting docs.
6. **Graph view** needs its own spec: node types (photo, person, place, day/event), edge rules, layout library, performance limits, accessibility fallback.
7. **Evaluation on public data.** Pick datasets whose licenses allow use in an AGPL project's test pipeline (verify each). Expect accuracy on real phone libraries to differ from the benchmark numbers.
8. **Effort grows.** Server-first plus RAW, video, bento, list and graph views makes v1.0 noticeably bigger than the 24-week browser-only estimate. Re-estimate during the revision.
