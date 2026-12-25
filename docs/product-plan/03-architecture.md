# 03. Architecture

Back to [index](./README.md). Previous: [02 Product requirements](./02-product-requirements.md). Next: [04 Browse, sort, filter](./04-browse-sort-filter.md).

Revised 2026-12-20 to match the owner's decisions in [11](./11-decisions.md). The earlier draft of this file described a browser-only app with an optional server. That design is withdrawn; [section 13](#13-what-changed-from-the-browser-first-plan) lists what changed.

## 1. Decisions that shape everything

1. **Three parts: web client, self-hosted server, the user's bucket.** The browser is a client of a server the user runs. The server is required. There is no browser-only mode and no project-run service.
2. **Bring your own storage.** Originals and derived files live in a bucket the user owns: AWS S3, Google Cloud Storage, or another S3-compatible store. The server reaches it through one storage adapter interface ([section 4](#4-storage-adapters)).
3. **Encryption at rest with server-held keys.** Every object is encrypted on the server before it is written to the bucket. The storage provider sees ciphertext. The server holds the keys and decrypts in memory. This is **not end-to-end encryption** and nothing in the product may call it that ([section 5](#5-encryption-at-rest)).
4. **The server streams decrypted bytes.** Browsers never receive bucket credentials, bucket URLs or keys ([section 6](#6-serving-bytes-signed-urls-versus-encryption)).
5. **All ML runs on the server.** Tagging, semantic search and faces use onnxruntime in the worker. No model is downloaded to a browser.
6. **Every derived record carries `modelId@version`.** Vectors from different versions are never compared, and user corrections survive re-indexing.
7. **The browser talks only to the user's server.** Fonts, map tiles, glyphs and thumbnails all come from that origin. The server talks only to the user's bucket, plus downloads an administrator starts explicitly (model files, map extracts).
8. **Export is part of v1.0**, including a tool that recovers a library from the bucket and the master key alone.

## 2. System overview

```mermaid
flowchart LR
  subgraph Browser["Web client (any modern browser)"]
    UI["React UI<br/>timeline, list, bento, viewer,<br/>map, graph, people, search"]
    LW["Layout worker<br/>justified rows, bento packing,<br/>map clustering"]
    SW["Service worker<br/>app shell only"]
  end

  subgraph Host["Self-hosted server (docker compose)"]
    AUTH["Auth service: Better Auth (Node)<br/>sign-in, sessions, passkeys,<br/>setup, invites, roles"]
    API["API: FastAPI<br/>upload, media streams,<br/>facets, search, graph, tiles"]
    WRK["Worker<br/>ExifTool, libvips, LibRaw, ffmpeg,<br/>onnxruntime (CPU / CUDA)"]
    PG[("Postgres + pgvector<br/>metadata, embeddings, jobs,<br/>wrapped keys, sessions")]
    CACHE[("Local cache<br/>thumbnail ciphertext,<br/>tiles, models")]
    MK["Master key file<br/>(outside the database<br/>and the bucket)"]
  end

  subgraph Cloud["User's bucket (S3, GCS, S3-compatible)"]
    OBJ[("Encrypted objects<br/>originals, thumbnails, previews,<br/>video proxies, face crops")]
    BK[("Encrypted database backups")]
    TL[("Map tile archives<br/>(public data, not encrypted)")]
  end

  UI <-- "HTTPS, same origin,<br/>/api/auth/*" --> AUTH
  UI <-- "HTTPS, same origin,<br/>session cookie" --> API
  AUTH <--> PG
  UI <--> LW
  API <--> PG
  WRK <--> PG
  API --> MK
  WRK --> MK
  API <-- "storage adapter" --> OBJ
  WRK <-- "storage adapter" --> OBJ
  WRK --> BK
  API --> TL
  API <--> CACHE
  WRK <--> CACHE
```

Three things are worth reading off the diagram. Nothing connects the browser to the bucket. The master key is on the server host and nowhere else. Postgres holds everything searchable in plaintext, so the server host is the thing to protect.

## 3. Components

### 3.1 Web client

| Concern | Choice | Notes |
|---|---|---|
| Framework | React 19 + TypeScript + Vite (already in the repo) | Stays a single-page app served by the API container as static files. |
| Server state | TanStack Query (MIT) | Caching, retries, optimistic updates. Replaces the `localStorage` store (`src/App.tsx:16`). |
| Routing | React Router (MIT), filters in URL search params | Verify the current major version before adding. |
| Virtualization | `@tanstack/react-virtual` (MIT) | Used by the timeline, list and bento views ([04](./04-browse-sort-filter.md)). |
| Layout worker | One Web Worker (Comlink, Apache-2.0) | Computes justified rows and bento packing from a compact index, and runs `supercluster` for the map. No user data is stored by it. |
| Map | MapLibre GL JS + PMTiles (both BSD-3-Clause) | Tiles come from the server ([07](./07-map-and-places.md)). |
| Graph | sigma.js + graphology (MIT; verify) | See [12](./12-graph-view.md). |
| Uploads | `fetch` with chunked `PUT` requests | Resumable; described in [section 9.1](#91-upload). |
| Local storage | None for library data | The browser HTTP cache holds thumbnails it has fetched. A service worker caches the app shell so the app opens quickly and can be installed. |
| i18n | `react-i18next` with ICU plurals | English first. |

Nothing in the client needs WebGPU, WebAssembly threads, OPFS or cross-origin isolation, which is what makes full Safari and iOS support practical ([02 section 6.6](./02-product-requirements.md#66-browser-support)).

### 3.2 Server

| Concern | Choice | Notes |
|---|---|---|
| API | FastAPI, SQLAlchemy 2 (async), psycopg 3, Alembic | One image, two entry points: `api` and `worker`. Validates the auth service's session cookie ([section 7](#7-authentication-and-users)). |
| Auth | Better Auth on Node, in its own small service (`auth/`) | [11 Q19b](./11-decisions.md). Shares the database; Alembic owns its tables. |
| Database | Postgres 16+ with pgvector | HNSW indexes for image and face embeddings. `halfvec` storage for image vectors (needs pgvector 0.7 or later; verify). |
| Object storage | The user's bucket through the adapter in [section 4](#4-storage-adapters) | |
| Encryption | Envelope encryption, AES-256-GCM, Python `cryptography` | [Section 5](#5-encryption-at-rest). |
| Job queue | A `jobs` table polled with `SELECT … FOR UPDATE SKIP LOCKED` | No Redis, no broker. |
| Media tools | ExifTool, libvips (pyvips), libheif, LibRaw (rawpy), ffmpeg | [Section 9.4](#94-decoders). |
| ML runtime | Python onnxruntime, CPU by default, CUDA optional | [Section 10](#10-models-on-the-server). |
| Clustering | scikit-learn HDBSCAN | [06](./06-faces-and-people.md). |
| Live updates | Server-Sent Events on `/api/events` | Tells open clients that assets, jobs or albums changed. |
| License | AGPL-3.0, same repository, directory `server/` | |

## 4. Storage adapters

### 4.1 Interface

All bucket access goes through one async interface. Nothing above it knows which provider is in use, and nothing below it knows about encryption.

```python
class ObjectStore(Protocol):
    async def put(self, key: str, body: AsyncIterator[bytes], *, size: int | None) -> None: ...
    async def get(self, key: str, *, byte_range: tuple[int, int] | None = None) -> AsyncIterator[bytes]: ...
    async def head(self, key: str) -> ObjectInfo | None: ...
    async def delete(self, keys: Sequence[str]) -> None: ...
    async def list(self, prefix: str, *, cursor: str | None = None) -> Page: ...
    async def copy(self, src: str, dst: str) -> None: ...
    async def start_multipart(self, key: str) -> str: ...
    async def put_part(self, key: str, upload_id: str, part: int, body: bytes) -> PartRef: ...
    async def finish_multipart(self, key: str, upload_id: str, parts: Sequence[PartRef]) -> None: ...
    async def abort_multipart(self, key: str, upload_id: str) -> None: ...
    async def presign_get(self, key: str, ttl_s: int) -> str: ...   # not used for user content in v1.0
    async def check(self) -> StoreReport: ...                       # see 4.5
```

`get` with `byte_range` is required, not optional: video seeking and PMTiles both depend on it. A conformance test suite runs the same cases against every adapter, including ranges, multipart uploads above 5 GB, deletes of missing keys, and listing with pagination.

### 4.2 Adapters

| Adapter | Library | Covers | Notes |
|---|---|---|---|
| `S3Store` | `aioboto3` (Apache-2.0), which wraps `aiobotocore` and `boto3`. Verify maintenance and pin versions together. | AWS S3, MinIO, Cloudflare R2, Backblaze B2 (S3 API), Wasabi, Garage, and other S3-compatible stores | Custom endpoint URL, region and path-style flag are settings. Recent boto3 releases changed default request checksums in a way that broke some S3-compatible stores; pin and test per provider (verify). |
| `GCSStore` | `google-cloud-storage` (Apache-2.0) | Google Cloud Storage with a service-account key | The library is synchronous; calls run in a thread pool. `gcloud-aio-storage` is an async alternative (verify license and maintenance). Uses resumable uploads instead of S3 multipart. |
| `FileStore` | Standard library | A local directory | For tests and development only in v1.0. Whether plain local disk becomes a supported target is an open question ([09 Q20](./09-risks-and-open-questions.md#22-open)). People who want on-premises storage run MinIO or Garage. |

GCS also offers an S3-compatible XML API with HMAC keys. It is not the supported path, because multipart and checksum behaviour differ (verify), but it works as a fallback.

### 4.3 Credentials

- Bucket credentials are entered once in the setup wizard by the instance owner, over HTTPS, and sent to the server. They are never sent back to any browser; the settings page shows only the provider, bucket name and the last four characters of the key id.
- They are stored in Postgres encrypted with the master key ([section 5.2](#52-key-hierarchy)). Alternatively the operator supplies them as environment variables or mounted secret files, in which case the wizard skips that step.
- The documentation gives a least-privilege policy for each provider: read, write, delete and list on one bucket and nothing else. The server never needs permission to create buckets or change bucket policy.
- Credentials are excluded from logs, error messages and database backups in plaintext (backups are encrypted, section 5.5).

### 4.4 Bucket layout

| Prefix | Contents | Encrypted |
|---|---|---|
| `o/<2 hex>/<uuid>` | Originals | Yes |
| `d/<2 hex>/<uuid>` | Derived files: thumbnails, previews, video proxies, posters, face crops | Yes |
| `keys/` | Wrapped library keys (small JSON files) | Wrapped by the master key |
| `backups/` | Database dumps | Yes |
| `tiles/` | PMTiles archives | No (public map data) |
| `meta/instance.json` | Instance id, format version, creation date | No (contains nothing personal) |

Object names are random. No file name, date, album or user name appears in a key or in object metadata. The provider can still see object counts, sizes and access times.

### 4.5 Connection checks

`check()` runs when a bucket is connected and again daily. The result is shown under Settings › Storage.

| Check | How | If it fails |
|---|---|---|
| Write, read, range read, delete | Round trip of a small probe object | Block setup |
| Public access | S3: public access block and policy status; GCS: IAM bindings for `allUsers` (best effort; verify the calls each provider allows with least privilege) | Block setup unless the owner overrides after a plain warning |
| Versioning | Bucket versioning status | Warn: deleted objects are retained and billed, and "delete all face data" does not remove old versions |
| Lifecycle rules | List rules | Warn if a rule would expire or transition objects under `o/` or `d/` |
| Incomplete multipart uploads | Presence of an abort rule | Recommend one (7 days) |
| Instance marker | `meta/instance.json` matches this server | Refuse to use a bucket that belongs to another instance unless restoring |
| Clock skew | Compare server time with response `Date` | Warn above 5 minutes (signatures fail) |

### 4.6 Cost and egress

The server is on the path of every byte, so bucket traffic depends on where the server runs.

| Item | 10k photos | 100k photos | Note |
|---|---|---|---|
| Originals (3.5 MB average) | 35 GB | 350 GB | Video and RAW raise this quickly: RAW is 25–60 MB per file, video roughly 100–400 MB per minute at 4K |
| Thumbnails 256 px (12 kB) | 120 MB | 1.2 GB | |
| Previews 2048 px (350 kB) | 3.5 GB | 35 GB | Generated at upload; can be made lazy by setting |
| Video proxies | about 60 MB per minute at 720p | | |
| Write requests per photo | about 3, more for multipart originals | | Original, thumbnail and preview. Key records are in Postgres, not separate objects. |

- A server running outside the provider's network pays the provider's egress price every time it reads an object the local cache does not hold. Some providers charge nothing for egress and some charge per GB (verify current pricing for each before recommending one).
- To keep reads down, the server keeps a local cache of thumbnail ciphertext (default cap 5 GB) and of tile ranges. Timeline scrolling is then served without touching the bucket.
- Re-indexing with a new model reads the 2048 px preview of every photo once. Re-keying a library ([section 5.5](#55-key-management-backup-and-rotation)) reads and rewrites everything.
- Settings › Storage shows bytes stored by class, and bytes read from and written to the bucket in the last 30 days, so the bill is not a surprise.

## 5. Encryption at rest

### 5.1 What it does and does not protect

| Threat | Protected? |
|---|---|
| The storage provider, or anyone who obtains the bucket contents, reads photos | Yes. They see ciphertext, object sizes and access patterns. |
| A leaked bucket credential | Yes for confidentiality. No for availability: the holder can delete objects. |
| A misconfigured public bucket | Yes for confidentiality. |
| Someone with access to the server host, its disk, or its memory | No. The server holds the master key and decrypted metadata. |
| The server operator reading another household member's photos | No. The operator controls the keys. The sign-up screen for invited users says so. |
| A stolen database backup taken from the bucket | Yes, backups are encrypted. A plaintext `pg_dump` made by the operator is not. |

The wording in the UI and README is "encrypted before it reaches your storage provider; your server holds the keys". The term "end-to-end" is reserved for a possible later mode in which keys never leave the user's devices, which would disable server ML and search ([09 Q21](./09-risks-and-open-questions.md#22-open)).

### 5.2 Key hierarchy

```mermaid
flowchart TD
  MK["Master key (256-bit)<br/>file on the server host<br/>+ printed recovery kit"]
  LK["Library key (256-bit), one per library<br/>stored wrapped in Postgres<br/>and in the bucket under keys/"]
  DEK["Data key (256-bit), one per object<br/>stored wrapped in the object header<br/>and in Postgres"]
  OBJ["Object ciphertext<br/>AES-256-GCM in 1 MiB chunks"]
  CRED["Bucket credentials,<br/>passkey and session secrets"]

  MK -- "wraps (AES-256-GCM)" --> LK
  LK -- wraps --> DEK
  DEK -- encrypts --> OBJ
  MK -- encrypts --> CRED
```

The owner's decision calls for per-object data keys wrapped by a server master key. This design adds one level between them, a per-library key, for one reason: rotating the master key then means rewrapping a handful of library keys instead of rewriting the header of every object in the bucket. The data key for an object is still unique to that object.

Because each object header carries its own wrapped data key, and the wrapped library keys are also in the bucket, **the bucket plus the master key is enough to decrypt every file**, even if the database is lost. The database is still needed for albums, tags, people and dates that were edited by hand, which is why it is backed up to the bucket.

### 5.3 Object format

```
magic "OPH1" | format version | library id | library-key version
| wrapped data key (nonce + ciphertext + tag) | nonce prefix (7 bytes) | chunk size (default 1 MiB)
| chunk 0 | chunk 1 | … | final chunk
```

- Each chunk is AES-256-GCM with a nonce made of the random prefix, a 32-bit chunk counter and a one-byte final-chunk flag. The header is authenticated as associated data on every chunk. This is the STREAM construction used by other streaming AEAD designs; it prevents chunk reordering, truncation and splicing between objects.
- Chunking is what allows range reads. To serve bytes 50–60 MB of a video, the server fetches only the chunks that cover that range, decrypts them and trims.
- Implementation uses `AESGCM` from the Python `cryptography` package (Apache-2.0 / BSD). No primitive is implemented in this repository. Tink's streaming AEAD was considered; whether its Python binding supports random-access reads needs checking (verify).
- The format is written up as a design document with test vectors and reviewed by someone outside the project before v1.0 (backlog OP-017, [10](./10-backlog.md)). Until that review is recorded the README says the encryption design is unreviewed.

### 5.4 What is encrypted

| Data | Where | Encrypted | Why |
|---|---|---|---|
| Originals (photos, RAW, video) | Bucket | Yes | |
| Thumbnails, previews, video proxies, posters | Bucket | Yes | A thumbnail is the photo. Same format as originals. |
| Face crops | Bucket | Yes | Biometric source material |
| Database backups | Bucket | Yes | They contain everything below |
| Map tile archives | Bucket | No | Public OpenStreetMap data. Encrypting adds cost and protects nothing in the file. Range reads do reveal roughly which regions are viewed; operators who mind keep tiles on local disk ([07](./07-map-and-places.md#42-where-the-tiles-come-from)). |
| Image and face embeddings | Postgres | No, at the application level | pgvector must see the vectors to index and search them |
| Metadata: file names, dates, GPS, captions, tags, people names | Postgres | No, at the application level | Needed in plaintext for filters and search |
| Bucket credentials | Postgres | Yes, with the master key | |
| Password hashes | Postgres | argon2id | |
| Thumbnail cache on the server | Local disk | Yes (it stores ciphertext as fetched) | Decryption happens per request in memory |
| Model files, tile cache | Local disk | No | Not personal data |

### 5.5 Key management, backup and rotation

**If the master key is lost, the library is lost.** Nobody can recover it: not the project, not the storage provider, not the server administrator. The database and the bucket are useless without it. Every surface that touches the key says this in those words.

| Topic | Design |
|---|---|
| Generation | 32 bytes from the operating system's CSPRNG on first run, written to the path in `OPENPHOTOS_MASTER_KEY_FILE` with mode 0600. Mounted into the containers as a compose secret. Never written to Postgres or the bucket. |
| Recovery kit | The setup wizard shows the key as a base32 string with a checksum, offers a printable PDF, and does not continue until the owner types back the last eight characters. The wizard says where the key file lives so it can be included in host backups. |
| Startup check | The server decrypts a known canary with the key. On mismatch it refuses to start and explains, instead of running and writing objects under a wrong key. |
| Optional passphrase mode | The key file can itself be encrypted with a passphrase (argon2id). The server then starts locked and the owner unlocks it in the browser after each restart. Off by default, because an unattended restart would leave the library unavailable. |
| External KMS | Not in v1.0. Using the same cloud provider's KMS for the master key would hand that provider the means to read the bucket, which defeats the purpose. A KMS at a different provider, or a hardware token, is a later option. |
| Rotating the master key | Generate a new key, rewrap every library key and the stored credentials, write the new wrapped keys to Postgres and `keys/`, show a new recovery kit. Takes seconds and touches no photo objects. Do it when an administrator leaves or the host is rebuilt. |
| Re-keying a library | If the master key or a library key may have been copied, rotation is not enough, because an old wrapped key plus the old master key still opens everything. "Re-key library" creates a new library key and re-encrypts every object with new data keys as a background job. It reads and rewrites the whole library, which costs time and, on some providers, egress fees. The UI gives the estimate before starting. |
| Database backup | A nightly job writes `pg_dump` output through the same envelope format to `backups/` (sooner after larger changes), keeps copies of 14 days and 8 weekly ones by default, and records the last success in Settings. A restore command rebuilds an instance from a bucket and a master key. |
| Restore drill | The release checklist includes restoring a test instance from its bucket and recovery kit. The docs tell operators to do the same once. |
| Without the database | `openphotos recover` walks `o/`, reads each header, unwraps keys and writes decrypted originals to a directory. It needs only bucket credentials and the master key ([08 Phase 8](./08-roadmap.md#phase-8-sharing-export-and-polish-6-weeks)). |

### 5.6 The Postgres volume

Postgres holds file names, dates, coordinates, tags, people names, embeddings and wrapped keys. Encrypting the bucket does not protect any of that.

- The database runs on the server host, in the compose stack, on a local volume. A managed cloud database is possible but discouraged in the docs: it moves all metadata and embeddings to a provider in plaintext.
- The operator is asked to put the Docker volume on an encrypted disk (LUKS, FileVault, BitLocker). The setup guide explains how and the admin page shows a reminder until the owner ticks "this host uses disk encryption". The server cannot verify it.
- The database port is not published outside the compose network.
- Column-level encryption of metadata is not planned. It would break filtering and search and would use the same master key that sits on the same host.

## 6. Serving bytes: signed URLs versus encryption

The consequences list in [11](./11-decisions.md) mentions presigned URLs for direct upload and download. Taken with the encryption decision, that does not work as written: a browser that fetches an object with a presigned URL receives ciphertext it cannot display, and a browser that uploads through one sends plaintext to the provider. One of the two has to give.

| | A. Server streams decrypted bytes (chosen) | B. Client decrypts with a short-lived key |
|---|---|---|
| Download path | Browser → server → bucket; server decrypts and streams | Browser gets a presigned URL and the object's data key from the server, fetches ciphertext from the bucket, decrypts with WebCrypto |
| Upload path | Browser → server; server hashes, encrypts and writes to the bucket | Browser encrypts with a data key issued by the server, uploads to a presigned URL |
| Where keys exist | Server only | Server and every browser that viewed a file. A data key cannot be made short-lived: once issued it opens that object until the object is re-encrypted. |
| `<img>`, `<video>`, lazy loading, HTTP caching | Work unchanged, including range requests for video | Need Blob URLs or a service worker that decrypts; video seeking needs Media Source Extensions or custom range logic |
| Safari and iOS | Plain HTTP; no special cases | Heaviest on the weakest devices; memory pressure for large files |
| Bucket setup | Private bucket, no CORS rules | CORS rules per provider; bucket host visible to browsers |
| Third-party requests from the browser | None | Every image request goes to the storage provider |
| Server load | All bytes pass through the server; AES-GCM is cheap, bandwidth is the limit | Server handles metadata only |
| Egress | Bucket → server → browser. Two hops if the server is at home and the bucket is in a cloud | Bucket → browser |

**Decision: A.** Reasons, in order:

1. It is what the owner decided: the server holds the keys and decrypts in memory. Option B moves keys into browsers.
2. The server must read every object anyway to run ML, make thumbnails and transcode video, so option B does not remove the server from the data path, only from viewing.
3. It keeps the rule that the browser talks to one origin, and makes full Safari and iOS support a matter of ordinary HTTP.
4. It needs no bucket CORS configuration, which is a common source of the misconfigurations in [09 R3](./09-risks-and-open-questions.md#1-risk-register).

Trade-offs accepted:

- The server's uplink bounds viewing and upload speed, and the server must be up for anyone to see anything.
- No CDN can sit in front of media.
- A home server with a cloud bucket pays egress on cache misses ([section 4.6](#46-cost-and-egress)).

Mitigations: thumbnails are cached on the server as ciphertext; responses for thumbnails and previews carry `Cache-Control: private, max-age=31536000, immutable` so each browser fetches them once; originals are fetched only when the viewer zooms past the preview or the user downloads. Decrypted thumbnails therefore sit in the browser's HTTP cache on the user's device, and signing out offers "also clear cached photos on this device".

`presign_get` stays in the adapter interface but is unused for user content in v1.0. Its intended later use is the possible end-to-end mode, where option B is the only choice.

Media endpoints:

| Endpoint | Returns | Cache |
|---|---|---|
| `GET /api/assets/{id}/thumb` | 256 px WebP | immutable, 1 year |
| `GET /api/assets/{id}/preview` | 2048 px WebP (or JPEG) | immutable, 1 year |
| `GET /api/assets/{id}/original` | Original bytes, `Range` supported, `Content-Disposition` with the file name | private, revalidate |
| `GET /api/assets/{id}/video` | H.264/AAC MP4 proxy, `Range` supported | private, 1 day |

Every one of them checks the session and library ownership. URLs include a content version so that a replaced derivative is not served from cache.

## 7. Authentication and users

Accounts live in a separate **auth service** ([11 Q19b](./11-decisions.md)): [Better Auth](https://better-auth.com/) (MIT) on Node, in `auth/`, serving `/api/auth/*` on the same origin as the API. It writes the account tables in the shared Postgres; Alembic owns their schema and Better Auth never migrates. FastAPI does not sign anyone in: it verifies the signature of the session cookie with the shared secret, looks the session up and checks expiry, absolute lifetime and whether the user is disabled. Details: `auth/README.md` and `server/README.md` ("Session cookie contract").

| Topic | Design |
|---|---|
| Implementation | Better Auth with its admin plugin (roles, disabling; impersonation off) and passkey plugin, plus an OpenPhotos plugin for setup, invites, reset links and the audit log. A route allowlist keeps every other Better Auth route unreachable. |
| Scope | One instance serves one household: a handful of accounts that trust the operator. It is not a multi-tenant service. |
| Roles | **Owner**: runs setup, manages storage, keys, users, feature switches. **Admin**: manages member invites. **Member**: has a library, uploads, edits, shares. More than one owner is allowed; a database trigger keeps at least one active owner. |
| Libraries | One private library per user in v1.0. The API server creates it on the user's first request, in one transaction with its library key (the auth service never holds the master key, so it creates users only). Every row carries `libraryId` and every query filters on it. A shared household library is an open question ([09 Q19](./09-risks-and-open-questions.md#22-open)). |
| Sign-up | No open registration (Better Auth sign-up is disabled). The first visitor creates the owner account during setup, with a setup token from the auth service log. Others join by invite link (single use, 7-day expiry, only a hash stored). |
| Passwords | argon2id (`@node-rs/argon2`, MIT; m = 19 MiB, t = 2, p = 1, the same parameters and PHC format as the earlier Python code, so existing hashes verify), minimum 12 characters, checked against a bundled list of common passwords. No composition rules. |
| Passkeys | WebAuthn through Better Auth's passkey plugin (`@better-auth/passkey`, MIT, built on SimpleWebAuthn). A user can add passkeys and sign in with one without typing a password. The password remains as the fallback in v1.0. Passkeys need HTTPS, or `localhost` for development. The relying party ID and allowed origins are configuration (`OPENPHOTOS_PASSKEY_RP_ID`, `OPENPHOTOS_PASSKEY_ORIGINS`, defaulting to the public URL); user verification and discoverable credentials are required. |
| Sessions | Better Auth session token (about 190 bits) in a `__Host-` cookie, `HttpOnly; Secure; SameSite=Lax`, signed with HMAC-SHA256; the database row holds the token, which is useless as a cookie without the signing secret. 30-day sliding expiry, 90-day absolute lifetime, 12 hours for owner-only pages. Settings lists sessions with device and last use, and can revoke each. |
| CSRF | Same-origin deployment, `SameSite=Lax`, and a required custom header (`X-OpenPhotos-CSRF: 1`) on state-changing requests in both services; the auth service also applies Better Auth's trusted-origin check. |
| Rate limits | Better Auth's limiter, per client address and route, stored in Postgres: sign-in 5 a minute, invite acceptance and link routes 10 a minute. Share-link passwords will be limited the same way. There is no per-account lockout. |
| Recovery | An owner can issue a reset link for a member. A lost owner password with no second owner is reset from the host with `openphotos admin reset-owner`. Neither path touches the master key. |
| Shared albums | Album shares by email (`album_shares`); every media route requires a signed-in recipient. No public, unauthenticated routes ([11 Q20](./11-decisions.md)). |
| API tokens | Scoped tokens for scripts and a future uploader app. After v1.0. |
| OIDC | After v1.0. |
| Audit log | Sign-ins, failed sign-ins, user changes, storage and key changes, feature switches, face-data deletion, share-link creation. No photo content. Kept 180 days. |

## 8. Data model

Fields are written as the API exposes them (camelCase); columns are the snake_case equivalents. Primary keys are UUIDv7. Every table below except `User`, `Session`, `Passkey`, `Invite` and `StorageConfig` has a `libraryId`.

### 8.1 Asset

| Field | Type | Notes |
|---|---|---|
| `id` | uuid | |
| `sha256` | hex, unique per library | Hash of the plaintext original. Exact-duplicate key. |
| `fileName` | string | Original name with extension |
| `mime` | string | `image/jpeg`, `image/heic`, `image/x-adobe-dng`, `video/mp4`, … |
| `kind` | `photo` \| `video` | Format lives in `mime`. RAW is a photo whose `isRaw` is true. Screenshot and document are tags surfaced through the Type facet. |
| `isRaw` | bool | |
| `pairedWith` | asset id \| null | Links a RAW file to the JPEG shot with it; the pair shows as one tile |
| `bytes`, `width`, `height` | int | Width and height after applying orientation |
| `durationMs`, `videoCodec`, `hasAudio` | | Video only |
| `orientation` | 1–8 | As read |
| `takenAtLocal` | `YYYY-MM-DDTHH:mm:ss` | Wall-clock capture time. Timeline sort and group key. |
| `tzOffsetMin` | int \| null | From `OffsetTimeOriginal`, or user-set |
| `takenAtUtc` | timestamp \| null | Only when the offset is known |
| `takenAtSource` | `exif` \| `exif-no-tz` \| `video-meta` \| `file-mtime` \| `user` | Shown in the info panel |
| `uploadedAt`, `uploadedBy` | timestamp, user id | |
| `favorite` | bool | |
| `trashedAt` | timestamp \| null | Soft delete |
| `gps` | `{lat, lon, alt?, source: 'exif' \| 'user'}` \| null | |
| `placeId`, `placeOverride` | id \| null | Override wins |
| `cameraId` | id \| null | |
| `eventId` | id \| null | Set by event segmentation ([12](./12-graph-view.md#22-events)) |
| `caption` | string \| null | User text; used as `alt` |
| `phash` | 64-bit | dHash of the thumbnail, for near-duplicates |
| `dominantColor` | 3 bytes | Tile placeholder |
| `rev` | int | Incremented on change; used for optimistic concurrency (`If-Match`) and cache keys |

Naive EXIF times are never converted to UTC. `takenAtLocal` is stored as read, and `takenAtSource` records how trustworthy it is.

### 8.2 Other tables

| Table | Fields | Notes |
|---|---|---|
| `User` | `id`, `email`, `displayName`, `role`, `emailVerified`, `image`, `createdAt`, `updatedAt`, `banned`, `banReason`, `banExpires` | Better Auth's `user` model; written by the auth service |
| `Session`, `Account`, `Verification`, `RateLimit`, `Passkey` | Better Auth's models (`Account` holds the password hash for the `credential` provider) | Written by the auth service; schema owned by Alembic |
| `Invite` | `tokenHash`, `purpose` (`invite` \| `reset`), `role`, `userId?`, `createdBy`, `expiresAt`, `usedAt`, `usedBy` | [Section 7](#7-authentication-and-users) |
| `Library` | `id`, `ownerId`, `name`, `keyVersion`, `wrappedKey` | |
| `StorageConfig` | `provider`, `bucket`, `region`, `endpoint`, `pathStyle`, `credentialsEnc`, `lastCheck` | One per instance in v1.0 |
| `StoredObject` | `id`, `assetId?`, `role` (`original` \| `thumb256` \| `preview2048` \| `video720` \| `poster` \| `facecrop` \| `thumb_s` \| `thumb_m`), `key`, `bytes`, `wrappedDataKey`, `libraryKeyVersion`, `formatVersion` | Source of truth for what is in the bucket; purge deletes by this table |
| `Upload` | `id`, `userId`, `fileName`, `bytes`, `receivedBytes`, `multipartId`, `state`, `expiresAt` | Resumable upload sessions |
| `Metadata` | `assetId`, `raw` (ExifTool JSON), `parserVersion` | Kept so fields can be re-derived without reading the bucket |
| `Camera` | `id`, `make`, `model`, `lens` | Normalized ("NIKON CORPORATION" → "Nikon") |
| `Album`, `AlbumAsset` | `id`, `name`, `coverAssetId`, `kind` (`manual` \| `smart`), `filter?`; `albumId`, `assetId`, `position`, `addedAt` | Many-to-many. Replaces `Photo.album` (`src/App.tsx:5`). |
| `Tag`, `AssetTag` | `id`, `key`, `label`, `source` (`taxonomy` \| `user`); `assetId`, `tagId`, `score`, `modelVersion`, `state` (`suggested` \| `accepted` \| `rejected`) | `rejected` suppresses re-suggestion |
| `Embedding` | `assetId`, `modelVersion`, `vector` (`halfvec(768)`) | HNSW index, cosine |
| `Face` | `id`, `assetId`, `bbox`, `landmarks`, `detScore`, `quality`, `vector` (`vector(128)`), `modelVersion`, `personId?`, `clusterId?`, `assignedBy` (`auto` \| `user`) | Exists only while faces are switched on |
| `Person` | `id`, `name?`, `hidden`, `coverFaceId` | Name is user-entered only |
| `CannotLink` | `faceId`, `personId` | "Not this person" and split results |
| `Place` | `id` (GeoNames id), `name`, `admin1`, `country`, `countryCode`, `lat`, `lon` | Rows only for places that have photos |
| `UserPlace` | `id`, `name`, `lat`, `lon`, `radiusM`, `private` | Personal places and private zones ([07](./07-map-and-places.md#8-privacy)) |
| `Event` | `id`, `startLocal`, `endLocal`, `placeId?`, `assetCount`, `title?` | [12](./12-graph-view.md#22-events) |
| `GraphEdge` | `aType`, `aId`, `bType`, `bId`, `count`, `firstAt`, `lastAt` | Aggregates behind the graph view |
| `Job` | `id`, `assetId?`, `stage`, `status`, `priority`, `modelVersion?`, `attempts`, `error?`, `runAfter`, `updatedAt` | One row per asset per stage |
| `ShareLink` | `tokenHash`, `scope` (asset ids or album), `expiresAt`, `passwordHash?`, `revokedAt?`, `stripLocation`, `allowDownload` | |
| `Setting`, `AuditLog` | | Feature switches with who and when |

## 9. Upload and job pipeline

### 9.1 Upload

- The client creates an upload session (`POST /api/uploads` with name, size, last-modified time) and sends the file in 8 MiB parts (`PUT /api/uploads/{id}/parts/{n}`). Four files upload in parallel by default. A part that fails is retried; a session survives a page reload or network drop for 7 days and resumes from `receivedBytes`.
- The API process hashes the plaintext stream (SHA-256), encrypts it chunk by chunk, and writes it to the bucket as a multipart upload. Plaintext is never written to the server's disk for the original. Memory use per upload is bounded by the part size.
- On completion the server compares the hash with existing assets in the library. A duplicate is discarded (the multipart upload is aborted or the object deleted) and reported as "already in your library".
- For files under 200 MB the client may hash first with WebCrypto and ask `POST /api/uploads/check`, which skips the transfer for known files. Larger files are hashed only on the server, because WebCrypto needs the whole file in memory.
- A new asset row is created with file name, size and upload time, and the pipeline below is queued. The photo appears in the timeline when its thumbnail is ready, typically within a second or two.
- Terminology: this is an **upload**. **Import** means bringing in a folder tree or an export archive with its sidecar metadata, which runs through the same upload path ([02 section 5.1](./02-product-requirements.md#51-library-and-upload)).

### 9.2 Stages

| Stage | Tool | Input | Output | Needs a switch |
|---|---|---|---|---|
| `store` | API process | upload stream | encrypted original, `sha256`; duplicate → stop | no |
| `metadata` | ExifTool | original (streamed from the bucket once, shared with the next stage) | `Metadata`, date fields, `gps`, `cameraId`, video duration and codec | no |
| `thumb` | libvips; LibRaw for RAW; ffmpeg for video | decoded image or poster frame | 256 px thumbnail, 2048 px preview, `width`, `height`, `phash`, `dominantColor` | no |
| `video` | ffmpeg | original video | 720p H.264/AAC MP4 proxy with `faststart` | no |
| `place` | in-process gazetteer | `gps` | `placeId` | no |
| `event` | SQL + small routine | dates and places | `eventId` | no |
| `embed` | onnxruntime | 2048 px preview (resized) | image embedding | smart search on |
| `tag` | NumPy | embedding | `AssetTag` suggestions | smart search on |
| `face-detect` | onnxruntime (YuNet) | preview | `Face` rows | faces on |
| `face-embed` | onnxruntime (SFace) | aligned crops | face vectors | faces on |
| `face-assign` | pgvector + HDBSCAN | face vectors | `personId` or suggestion | faces on |
| `graph` | SQL | assignments, places, events | `GraphEdge` rows | no |

### 9.3 Sequence

```mermaid
sequenceDiagram
  autonumber
  actor U as User
  participant C as Web client
  participant A as API
  participant B as Bucket
  participant DB as Postgres
  participant W as Worker

  U->>C: Choose files or drop a folder
  C->>A: POST /api/uploads (name, size)
  loop parts of 8 MiB
    C->>A: PUT part
    A->>A: hash, encrypt chunk (data key)
    A->>B: multipart part (ciphertext)
  end
  C->>A: POST complete
  A->>DB: sha256 exists in library?
  alt duplicate
    A->>B: abort / delete object
    A-->>C: already in your library
  else new
    A->>B: finish multipart
    A->>DB: Asset, StoredObject, Jobs (metadata, thumb, …)
    A-->>C: asset id
  end
  W->>DB: claim jobs (SKIP LOCKED)
  W->>B: get original (ciphertext)
  W->>W: decrypt in memory, ExifTool, decode, resize
  W->>B: put thumbnail and preview (ciphertext)
  W->>DB: metadata, dimensions, place, event
  DB-->>A: notify
  A-->>C: SSE: asset ready
  C->>A: GET /api/assets/{id}/thumb
  A->>B: get (or local cache)
  A-->>C: decrypted WebP
  opt smart search on
    W->>W: embed, score tags
    W->>DB: Embedding, AssetTag (suggested)
  end
  opt faces on
    W->>W: detect, align, embed
    W->>DB: Face rows, assignments
  end
  opt video
    W->>W: ffmpeg → 720p proxy
    W->>B: put proxy (ciphertext)
  end
```

### 9.4 Decoders

| Input | Tool | License (verify each) | Notes |
|---|---|---|---|
| Metadata for every format | ExifTool, run as a long-lived subprocess (`-stay_open`) | Perl Artistic / GPL; a separate program | One tool reads EXIF, XMP, IPTC, maker notes, QuickTime and RAW metadata. Also used to strip location on share. |
| JPEG, PNG, WebP, GIF, AVIF, TIFF | libvips through `pyvips` | LGPL-2.1+ (libvips); MIT (pyvips) | Shrink-on-load keeps memory low. Thumbnails are WebP at quality 80; every supported browser displays WebP. |
| HEIC / HEIF | libheif with libde265, loaded by libvips | LGPL-3.0 | HEVC is patent-encumbered in some jurisdictions ([09 R7](./09-risks-and-open-questions.md#1-risk-register)). |
| RAW (CR2, CR3, NEF, ARW, RAF, ORF, RW2, DNG, …) | LibRaw through `rawpy` | LibRaw: LGPL-2.1 or CDDL-1.0; rawpy: MIT | First choice is the embedded JPEG preview, which is fast and matches the camera's rendering. If it is missing or under 1600 px, LibRaw develops the file with camera white balance. The RAW original is stored untouched. Some new camera models will not decode until LibRaw adds them; those files are stored and shown with a placeholder. |
| Video (MP4, MOV, MKV, AVI, MTS, MPG, MXF, 3GP, WebM) | `ffprobe` and `ffmpeg` as subprocesses | LGPL-2.1+ or GPL depending on build; the distribution build with libx264 is GPL-2.0+ | Poster frame at 10% of duration; the proxy is H.264 High, 720p, AAC, about 2.5 Mbit/s. H.264 is the only codec every target browser plays. It is patent-encumbered ([09 R7](./09-risks-and-open-questions.md#1-risk-register)). `OPENPHOTOS_VIDEO_PROXY=off` stores and serves originals only. |

Not in v1.0: pairing Live Photos and motion photos (the still and the clip are stored as two assets), HLS or adaptive streaming, hardware transcoding (VAAPI, QSV, NVENC), HDR tone mapping beyond ffmpeg defaults.

### 9.5 Job runner rules

- Workers claim jobs with `FOR UPDATE SKIP LOCKED`. Concurrency defaults to the number of cores minus one, with at most one video transcode at a time.
- Priority order: `metadata` and `thumb` for fresh uploads first, then `place` and `event`, then ML, then `video`. A new upload always jumps ahead of a backlog re-index.
- A failed job retries three times with exponential backoff, then stays `failed` with the error text. Settings › Jobs lists failures with "Retry" and "Retry all".
- Each decode runs with a memory and time limit in a subprocess, so one malformed file cannot take the worker down. Decoders parse untrusted input; the worker container runs without network access to anything but Postgres and the bucket, as a non-root user, with a read-only root filesystem.
- A job whose worker dies is reclaimed after its lease expires (default 10 minutes; 2 hours for `video`).
- Turning a feature off stops its stages. Turning it on queues them for every asset at low priority.
- The API exposes queue depth and throughput; the UI shows "Indexing 3,200 of 10,000" with pause.

## 10. Models on the server

| Model | Purpose | License (verify on the exact file) | Size (approximate, verify) |
|---|---|---|---|
| SigLIP base patch16-224, image and text encoders | Image embeddings, tags, text queries | Apache-2.0 | about 800 MB fp32 for both; about 400 MB fp16 |
| YuNet | Face detection | MIT (OpenCV Zoo) | under 1 MB |
| SFace | Face embeddings, 128-d | Apache-2.0 (OpenCV Zoo) | about 37 MB |
| PP-OCRv6 tiny detection, small recognition | Text in photos | Apache-2.0 | 23 MB |
| Label embeddings | Tag scoring | generated by this project | under 1 MB |

The final choice of image-text model is made by benchmark ([05](./05-classification-and-search.md#2-model-choice-and-benchmark-plan)).

Rules:

1. **A manifest drives everything.** `server/models/manifest.json` lists id, version, files, size, SHA-256, license, source URL, input size, normalization and embedding dimension. The worker refuses a file whose hash does not match.
2. **Where the files come from.** Face models and place data are small and ship inside the server image. The image-text model is fetched by the worker from the pinned upstream URL when an owner switches smart search on, after a confirmation that names the host and the size. For hosts without internet access, `openphotos models import <dir>` loads the same files from disk. No browser ever fetches a model.
3. **Every derived row records `modelVersion`.** Vectors from different versions are never compared.
4. **Upgrades re-index in the background.** Search keeps using the old vectors until the new set is complete, then switches and deletes the old ones. Upgrades are offered to the owner, never applied silently, because they cost bucket reads.
5. **One runtime, one preprocessing path.** With no browser inference there is no cross-runtime agreement problem. A golden-vector test still pins CPU and CUDA outputs to cosine ≥ 0.995.
6. **User corrections are model-independent.** Accepted and rejected tags, person assignments and `CannotLink` rows survive any re-index.

## 11. API surface

All routes are under `/api`, JSON unless noted, and require a session except `/s/*` and `/api/health`.

| Group | Routes (representative) | Spec |
|---|---|---|
| Setup and auth (auth service) | `POST /auth/setup`, `POST /auth/sign-in/email`, `/auth/passkey/*`, `GET /auth/list-sessions`, `POST /auth/invite/create`, `/auth/admin/*` | [Section 7](#7-authentication-and-users), `auth/README.md` |
| Account (FastAPI) | `GET /me`, `GET /admin/audit-log` | `server/README.md` |
| Storage and keys | `POST /admin/storage/check`, `PUT /admin/storage`, `POST /admin/keys/rotate`, `POST /admin/keys/rekey`, `GET /admin/storage/usage` | Sections 4, 5 |
| Uploads | `POST /uploads`, `PUT /uploads/{id}/parts/{n}`, `POST /uploads/{id}/complete`, `POST /uploads/check` | [9.1](#91-upload) |
| Media | `GET /assets/{id}/thumb`, `/preview`, `/original`, `/video` | [Section 6](#6-serving-bytes-signed-urls-versus-encryption) |
| Timeline and facets | `POST /timeline/index`, `POST /assets/query`, `POST /facets`, `GET /assets/{id}` | [04](./04-browse-sort-filter.md#53-index-and-performance) |
| Search | `POST /search`, `GET /search/vocab` | [05](./05-classification-and-search.md#6-search) |
| People | `GET /people`, `POST /people/merge`, `POST /faces/{id}/assign`, `DELETE /faces` | [06](./06-faces-and-people.md) |
| Map | `POST /map/points`, `GET /places`, `GET /tiles/{name}` (range) | [07](./07-map-and-places.md) |
| Graph | `POST /graph/overview`, `POST /graph/neighbors`, `POST /graph/edge-photos`, `POST /graph/table` | [12](./12-graph-view.md#7-server-endpoints) |
| Albums, tags, trash | CRUD routes | [02](./02-product-requirements.md) |
| Sharing and export | `POST /shares`, `GET /s/{token}`, `POST /exports`, `GET /exports/{id}/download` | [02](./02-product-requirements.md#57-sharing) |
| Events | `GET /events` (SSE) | |

Filters travel in POST bodies, not query strings, so that search text and ids do not end up in proxy access logs. The OpenAPI document generated by FastAPI is the contract for `/api/*` outside `/api/auth`; the TypeScript client is generated from it. The auth routes are Better Auth's and are listed in `auth/README.md`.

## 12. Deployment

### 12.1 Compose stack

`compose.yml` (OP-021); operator guide in [docs/self-hosting.md](../self-hosting.md), security model in [docs/design/security.md](../design/security.md).

| Service | Image | Purpose | Always on |
|---|---|---|---|
| `proxy` | `openphotos-web` (Caddy plus the built web client) | TLS with automatic certificates, security headers, the web client, routing to `auth` and `api`. The only service that publishes ports | Yes |
| `api` | `openphotos-server` | API on port 8080 | Yes |
| `auth` | `openphotos-auth` (Node) | Auth service on port 8081: `/api/auth/*` ([11 Q19b](./11-decisions.md)) | Yes |
| `worker` | same image as `api`, `worker` entry point | Job pipeline and ML | Yes |
| `migrate` | same image as `api`, `alembic upgrade head` | One-shot schema migration before `auth`, `api` and `worker` start | Runs on every `up` |
| `db` | `pgvector/pgvector` 0.8.7 on Postgres 16, pinned by digest | Database | Yes |
| `seaweedfs` | SeaweedFS | A local S3 bucket for all-in-one installs and trying OpenPhotos out | Profile `seaweedfs` |
| `worker-gpu` | `openphotos-server:cuda` | Worker with CUDA onnxruntime | Profile `gpu` (later) |

- Four services (web client as static files, `auth`, `api` + `worker`, `db`) plus the user's bucket, behind one origin: the reverse proxy sends `/api/auth/*` to `auth`, the rest of `/api/*` to `api`, and serves the web client for everything else. `auth` and `api` share `BETTER_AUTH_SECRET`, the session-cookie signing secret. `db`, `auth` and `api` sit on internal networks; only `api` and `worker` have outbound access (for the bucket).
- Images are built for `linux/amd64` and `linux/arm64` (CI builds both natively; nothing is published yet). The CUDA image is amd64 only.
- Configuration is by environment file (`.env`, from `.env.example`): public host name, database password, session secret, optional setup token, key directory. The bucket is connected in the setup wizard, or through `OPENPHOTOS_STORAGE_*` variables. Feature flags (`OPENPHOTOS_FACES=off`, `OPENPHOTOS_VIDEO_PROXY`) arrive with their features.
- HTTPS is required outside `localhost`: cookies are `Secure` and passkeys need a secure context. Caddy is always on and gets certificates itself; operators with their own proxy in front list it as a trusted proxy. A deployment reachable only over a VPN or tailnet is the recommended default; people an album is shared with need an account and must be able to reach the instance.
- Upgrades: pull, `docker compose up -d`; the one-shot `migrate` service applies migrations under a Postgres advisory lock (concurrent runs are serialized) and `auth`, `api` and `worker` start only after it succeeded. Every release is tested upgrading from the previous one.

### 12.2 Hardware

| | Minimum | Recommended |
|---|---|---|
| Use | Upload, browse, map, sharing; ML off or slow | Everything, including smart search and faces |
| CPU | 2 cores, x86-64 or arm64 | 4 or more cores |
| Memory | 4 GB | 8 GB (16 GB with a GPU worker) |
| Local disk | 20 GB: database, caches, images | 50 GB or more, on an encrypted volume |
| GPU | None | Optional NVIDIA GPU with 4 GB or more for embedding throughput (verify onnxruntime-gpu's CUDA and cuDNN requirements) |
| Network | Uplink sized for viewing; photos are served through the server | |

Rough database size: 2 to 3 GB per 100k photos including vectors and indexes (measure). Indexing throughput targets are in [02 section 6.2](./02-product-requirements.md#62-performance-budgets).

### 12.3 Operator duties

The self-hosting guide has a page called "Operator responsibilities" covering: backing up the master key and testing a restore; disk encryption on the host; keeping the instance updated; bucket policy and billing alerts; who has accounts; and the obligations that come with switching on face grouping ([06 section 7](./06-faces-and-people.md#7-operator-responsibilities)).

## 13. What changed from the browser-first plan

| Was | Now | Reason |
|---|---|---|
| Tier A (browser only, default) and Tier B (optional server) | Web client + required self-hosted server + user's bucket | [11 Q1, Q3](./11-decisions.md) |
| Originals in OPFS, metadata in IndexedDB (Dexie) | Originals encrypted in the bucket, metadata in Postgres | Q3 |
| Linked-folder mode for large libraries | Removed. Bucket capacity is not a constraint. | Q3 makes Q13 moot |
| onnxruntime-web on WebGPU/WASM, model download consent, Cache Storage | onnxruntime on the server; an owner switch instead of a per-device download | Q6 |
| COOP/COEP headers for threaded WASM | Not needed | Q6 |
| Facet bitsets and brute-force vector search in a worker | SQL facets and pgvector HNSW on the server | Follows from the above |
| In-repo browser clustering | HDBSCAN only | One runtime |
| Server-indexed versus E2EE sync modes; change log with hybrid clocks | One mode: the server is the source of truth, clients are online. E2EE is a possible later mode. | Q3 |
| Encrypted share bundle with a static viewer | Album sharing by email between accounts (public links dropped, [11 Q20](./11-decisions.md)) | A server always exists |
| RAW and video deferred | Both in the upload pipeline | Q7 |
| World map file as a static asset | Tile archives served by the server | Q14 |
| PWA that works fully offline | Installable app shell; browsing needs the server | Server-first |

## 14. Third-party licenses and obligations

OpenPhotos is AGPL-3.0. Everything below is believed compatible with distributing the client and the server images under AGPL-3.0, but each "verify" must be checked before the dependency is added. All entries go into `THIRD_PARTY_NOTICES.md`; the container image ships a generated license bundle for its system packages.

| Component | License | Obligation |
|---|---|---|
| React, React Router, TanStack Query and Virtual, chrono-node, supercluster (ISC), react-i18next, sigma.js, graphology | MIT / ISC (verify sigma and graphology packages individually) | Keep notices |
| Comlink | Apache-2.0 | Notice |
| MapLibre GL JS, PMTiles, Protomaps basemap styles | BSD-3-Clause (verify styles) | Notice |
| Manrope font | SIL OFL 1.1 | Include the license |
| FastAPI, SQLAlchemy, Alembic, pgvector, scikit-learn, NumPy, pyvips, rawpy | MIT / BSD / PostgreSQL License | Notice |
| Better Auth, `@better-auth/passkey`, SimpleWebAuthn, `pg`, `@node-rs/argon2`, zod (auth service) | MIT (`pg` brings two ISC packages) | Notice |
| psycopg 3 | LGPL-3.0 | Used as a library |
| `cryptography`, aioboto3, boto3, google-cloud-storage, onnxruntime | Apache-2.0 / BSD / MIT | Notice |
| libvips | LGPL-2.1+ | Dynamically linked system library; provide source location |
| libheif, libde265 | LGPL-3.0 | Same. HEVC patents: see R7 |
| LibRaw | LGPL-2.1 or CDDL-1.0 (verify) | Same |
| ExifTool | Perl Artistic License or GPL (verify) | Invoked as a separate program; ship its license |
| ffmpeg | LGPL-2.1+ or GPL-2.0+ depending on build flags | Invoked as a separate program. Record the build configuration of the binary in the image and ship the matching license. H.264 and AAC patents: see R7. |
| Postgres, Caddy (Apache-2.0), MinIO (AGPL-3.0) | Various | Separate services |
| OpenStreetMap data in tiles | ODbL 1.0 | Visible "© OpenStreetMap contributors" on the map |
| GeoNames | CC BY 4.0 | Attribution in About and on place pages |
| SigLIP weights; YuNet; SFace; PP-OCRv6 | Apache-2.0; MIT; Apache-2.0; Apache-2.0 (verify per file) | Notice |
| InsightFace pretrained weights | Non-commercial research use | **Not used.** See [06](./06-faces-and-people.md#3-model-licensing). |
| Public evaluation datasets | Per dataset | Downloaded by script for evaluation, never redistributed ([05](./05-classification-and-search.md#71-data-sets), [06](./06-faces-and-people.md#81-data)) |

A CI check fails when `package.json` or `auth/package.json` gains a runtime dependency that is missing from the notices file (the server's lock file is not checked yet). Contributions are accepted under the Developer Certificate of Origin (`Signed-off-by`), with no CLA ([11 Q15](./11-decisions.md)).
