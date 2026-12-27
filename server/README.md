# OpenPhotos server

FastAPI + SQLAlchemy 2 (async, psycopg 3) + Alembic on Postgres. One package, two entry points:
`api` and `worker` (the worker is a stub for now). Licensed AGPL-3.0, like the rest of the repository.
Design: `docs/product-plan/03-architecture.md` sections 3.2 and 8.

Status: skeleton, schema v1 (OP-010), the storage interface (OP-013) with the S3 and GCS adapters
(OP-014, OP-015), the envelope encryption library (OP-018) and the key lifecycle with encrypted
database backups (OP-019). Accounts (sign-in, sessions, invites, roles) are the auth service in
`auth/` (Better Auth); this server validates its session cookie and creates each user's library.
There are no upload or media routes yet.

## Layout

```
server/
  pyproject.toml, uv.lock      uv project (Python >= 3.11; CI and the image use 3.12)
  alembic.ini, migrations/     Alembic environment and versions
  src/openphotos/
    api/                       FastAPI app factory (main.py), routers, schemas, error bodies
    auth/                      session cookie validation, role checks, CSRF middleware, audit helper
    config.py                  pydantic-settings, env prefix OPENPHOTOS_
    logging.py                 JSON (or console) structured logging
    ids.py                     UUIDv7 generator
    storage/                   ObjectStore protocol, FileStore, MemoryStore, S3Store, GcsStore, key rules, retry
    crypto/                    envelope encryption, OPHE v1 objects, EncryptedStore (OP-018)
    keys/                      master key file, recovery kit, keyring, rotation (OP-019)
    backups/                   encrypted pg_dump backups and restore
    recovery/                  `openphotos recover`: the originals from the bucket and the kit alone (OP-065)
    jobs/                      Postgres job queue, handler registry, worker loop (OP-022), metadata stage
    media/                     pure-Python metadata parsers and capture-date resolution (OP-025)
    ml/faces_*.py              finding, comparing and grouping faces: numbers only, no I/O (OP-053)
    uploads/                   resumable encrypted uploads: sessions, parts, dedupe, cleanup (OP-023)
    api/assets.py, media/delivery.py   decrypting media delivery: Range, ETag, caching (OP-029)
    api/library.py, library/   listing, sync feed, favorites, trash, albums (OP-030)
    api/trash.py, api/usage.py, library/purge.py, orphans.py   trash, purge, orphan sweep, storage meter (OP-031)
    api/places.py, library/places.py, places/   place names, offline gazetteer (OP-025, OP-046)
    api/events.py, library/events.py   live updates: SSE fed by LISTEN/NOTIFY (OP-030)
    api/exports.py, export/    exports with JSON and XMP sidecars, in parts (OP-064)
    api/duplicates.py, library/similar.py, ml/shots.py   groups of photos that look alike, and the review (OP-066)
    api/smart_albums.py   saved filters (OP-066)
    api/tags.py, library/tags.py   the user's own tags
    api/suggested_tags.py, ml/suggest.py, ml/tag_words.py   tags that are suggested for them
    api/agents.py, agents/     connected apps: the MCP server at /mcp, its tools, links to a file
    api/imports.py, library/restore.py   putting back favorites, dates, places and albums (OP-064)
    cli.py                     `openphotos keys ...`, `backup ...`, `recover`, `storage sweep-orphans`, `worker`
    db/models.py               SQLAlchemy models (schema v1)
    db/session.py              async engine and sessionmaker
    worker.py                  worker entry point: key checks, signals, runs jobs/runner.py
  tests/
  Dockerfile                   multi-stage, non-root
```

## Run locally with uv

Install [uv](https://docs.astral.sh/uv/) (`pip install uv` works too), then:

```sh
cd server
uv sync
uv run api            # http://127.0.0.1:8080/api/health
```

`/api/health` does not need a database. To run migrations you need Postgres 16+ (the easiest way
is the `db` service of the compose file, below):

```sh
export OPENPHOTOS_DATABASE_URL=postgresql+psycopg://openphotos:openphotos@localhost:5432/openphotos
uv run alembic upgrade head
```

Settings (all optional): `OPENPHOTOS_DATABASE_URL`, `OPENPHOTOS_HOST`, `OPENPHOTOS_PORT`,
`OPENPHOTOS_LOG_LEVEL` (`DEBUG` covers OpenPhotos itself, never the S3 and HTTP libraries, which
would log signed requests), `OPENPHOTOS_LOG_FORMAT` (`json` or `console`). A `.env` file in `server/`
is read too. Session settings (`BETTER_AUTH_SECRET`, shared with the auth service) are listed under
[Accounts and sign-in](#accounts-and-sign-in); for local development over plain http set
`OPENPHOTOS_COOKIE_SECURE=false` in both services.

## Run with compose

From the repository root (development only; the production stack is `compose.yml`, see
[docs/self-hosting.md](../docs/self-hosting.md)):

```sh
docker compose -f compose.dev.yml up --build
curl http://localhost:8080/api/health
```

This starts Postgres (pgvector image), SeaweedFS (S3 API on 8333; dev credentials `openphotos` / `openphotos-dev-only` from `dev/seaweedfs-s3.json`), a one-shot
`migrate` service (`alembic upgrade head`), the API on 8080 and the auth service on 8081. The auth
service prints the first-run setup token: `docker compose -f compose.dev.yml logs auth`. Only Postgres needs to be up to run the server tests; start just it with
`docker compose -f compose.dev.yml up -d db`. The image tags in the compose file are pinned but
unverified: check they exist before relying on them.

## Checks and tests

```sh
uv run ruff check
uv run ruff format --check
uv run pyright
uv run pytest
```

The database tests (`tests/test_migrations.py`, `tests/test_better_auth_migration.py` and
`tests/auth/test_session_api.py`) run an upgrade, downgrade, upgrade round trip, check that the
models match the migration, check revision 0009's data conversion and last-owner trigger, and
check session validation against a real database (each test starts from a truncated schema). They need a Postgres database and are skipped, with a
reason, when none is configured:

```sh
export OPENPHOTOS_TEST_DATABASE_URL=postgresql+psycopg://openphotos:openphotos@localhost:5432/openphotos
uv run pytest
```

Use a throwaway database: the test downgrades to an empty schema. If
`OPENPHOTOS_TEST_DATABASE_URL` is unset, `OPENPHOTOS_DATABASE_URL` is used. Set
`OPENPHOTOS_REQUIRE_DB=1` to make a missing URL fail instead of skip (CI does this).

## Migrations

```sh
uv run alembic upgrade head            # apply
uv run alembic upgrade head --sql      # render SQL without a database
uv run alembic downgrade base          # roll back everything
uv run alembic revision --autogenerate -m "describe change"   # needs a database at head
```

Online runs take a Postgres advisory lock (`openphotos.db.MIGRATION_LOCK_ID`) inside the migration
transaction (`migrations/env.py`), so concurrent `upgrade` runs are serialized: the second waits,
then finds the schema at head. In production the one-shot `migrate` service of `compose.yml` runs
`alembic upgrade head` before `auth`, `api` and `worker` start. Revisions must stay transactional
(no autocommit blocks), or the lock would not cover them.

Migrations are hand-reviewed; always read an autogenerated revision before committing it. No
extension is used, pgvector neither: vectors are sealed in ordinary columns ([Smart search and
people](#smart-search-and-people)).

### Adding a migration

A migration runs on libraries people care about, so `tests/upgrade` upgrades a filled one. Each file
`tests/upgrade/library/<revision>.sql` adds what a library can hold since that revision, and the
tests start from several versions, upgrade with the real command, and compare every row and what two
people see and open in the app. With each new migration:

1. Write `tests/upgrade/library/<revision>.sql`: rows in the new tables, and `UPDATE`s that fill the
   new columns, including values that are easy to lose. Plain SQL with all columns named, made-up
   data only. If the migration stores nothing new, a comment that says so is enough. The tests fail
   until the file is there and every table and column has a value somewhere in the library.
2. If people can see the new data, check it in `test_upgrade_library.py` (`check_library` or
   `check_sharing`), under `if start >= "<revision>"`.
3. If the migration removes or rewrites something on purpose, name it in `GIVEN_UP` there, and
   check the new form.

Never change the files of earlier revisions, nor a migration that is on `main`: it has run on live
databases. The encrypted parts (`bucket.json`, and the keys and headers in `0015.sql`) were made
once with made-up keys, and show that files written then still open. A photo or key can be added to
the database without touching them.

### Migrations on a live site

On Cloudflare the deploy migrates the database first and replaces the containers afterwards. The
old version goes on running on the new schema for minutes, and for longer if the deploy fails after
the migration. So:

* **Expand, then contract.** One release adds (a table, a column, a constraint the old code already
  meets). Only a later one, when no running version uses the old form, removes, renames or
  tightens. A new `NOT NULL` column needs a server default, because the old code does not send it.
* **Short locks.** All revisions of a run are one transaction, and a lock is held until its end.
  `ALTER TABLE` stops even readers of the table. Adding a column, with a constant default too, takes
  no time. Avoid what reads or rewrites a large table (`assets`, `stored_objects`,
  `library_changes`): changing a type, a volatile default, a new check without `NOT VALID`.
  `CREATE INDEX` stops writes while it builds, and `CONCURRENTLY` is not possible in a transaction.
* **No long work.** Fill a new column of a large table with a job of the worker, in batches, and let
  the code cope with rows that are not filled yet.
* **All or nothing.** No autocommit blocks. A run that is stopped, or loses its connection, leaves
  the old version, and can be started again.

`migrations/env.py` limits the damage: an `ALTER TABLE` waits 15 seconds for a table that is in use
(a backup reads all of them for its whole run), because everyone who comes after it waits as well.
Then the run is rolled back and tried again, 12 times in all. For more patience:
`alembic -x lock_timeout=60s upgrade head`.

## Schema v1

Instance level: `users`, `sessions`, `accounts`, `verifications`, `rate_limits`, `passkeys` (the
auth service's Better Auth tables, revision 0009, which also dropped `auth_throttle`), `invites`
(revision 0002 added the `admin` role and reset links), `storage_config`, `settings`, `audit_log`,
`library_keys` and `system_keys` (revision 0003), `db_backups` (revision 0004), `places` (revision
0021: the places photos are in, copied from the gazetteer), `jwks`, `oauth_*` and `agent_links` (revision
0032: connected apps). A trigger on
`users` refuses any change that would leave no active owner.
Library scoped (all carry `library_id`): `libraries` (it is the library), `cameras`, `assets`,
`asset_metadata`, `stored_objects`, `uploads`, `jobs`, `place_names` and `personal_places` (revision
0021), `asset_location_plans` (revision 0023), `tags` and `asset_tags` (revision 0030),
`suggested_words` and `tag_refusals` (revision 0033). Primary keys are UUIDv7 generated in Python
(`openphotos.ids.uuid7`).

## Accounts and sign-in

Sign-in, sessions, first-run setup, invites, roles and password resets live in the **auth
service** (`auth/`, [Better Auth](https://better-auth.com/) on Node), which shares this server's
Postgres. Its routes are `/api/auth/*`; see [`auth/README.md`](../auth/README.md) for the routes,
configuration and security design. Decision: `docs/product-plan/11-decisions.md` Q19b. Design:
`docs/product-plan/03-architecture.md` section 7. Each user has one library of their own (09 Q19
default), which others see only through albums and the shared library ("Shared library"). The auth service creates users only; this server creates the library on the user's
first request that needs it (`GET /api/me` and every `/api/uploads` route), in one transaction
with its library key once keys are set up, because only this server holds the master key
(`src/openphotos/auth/library.py`).

This server does not sign anyone in. It validates the session cookie the auth service sets, in
`src/openphotos/auth/session.py`, and keeps the CSRF middleware and role checks. Alembic remains
the only owner of the schema, the auth service's tables included (revision 0009).

### Session cookie contract

FastAPI validates a request locally, against the shared database, without calling the auth service:

1. **Cookie**: `__Host-openphotos.session_token` (or `openphotos.session_token` when
   `OPENPHOTOS_COOKIE_SECURE=false`; only the name for the current mode is read).
2. **Signature**: the value is `encodeURIComponent(token + "." + signature)`, where `signature` is
   standard base64 (44 characters, with padding) of HMAC-SHA256 over the token, keyed with
   `BETTER_AUTH_SECRET`. This is how Better Auth signs its cookies (`better-call`
   `serializeSignedCookie`). The signature is compared in constant time before any database access.
   A cross-language test vector is checked on both sides (`tests/auth/test_session_units.py`,
   `auth/test/unit/better-auth.test.ts`), and CI's integration job signs in through the real
   auth service and calls this API with the cookie.
3. **Session row**: `sessions.token` equals the token, `expires_at` is in the future, `created_at`
   is less than `OPENPHOTOS_SESSION_MAX_DAYS` (90) days ago, and `impersonated_by` is null.
4. **User**: not banned (disabled), or banned with a `ban_expires` in the past.

Anything else is 401 `unauthenticated`. FastAPI never writes sessions: the 30-day sliding expiry
moves forward when the client calls `GET /api/auth/get-session` (Better Auth refreshes it at most
once a day). `require_role("owner", ...)` from `openphotos.auth.deps` checks the role and, for
owner and admin routes, that the session is younger than `OPENPHOTOS_ELEVATED_SESSION_HOURS` (12);
an older session gets 403 `reauth_required` and the client signs in again. Only one
`BETTER_AUTH_SECRET` is supported here: Better Auth's secret rotation (`BETTER_AUTH_SECRETS`) is
not, so rotating the secret signs everyone out.

### Endpoints here

| Route | Who | Purpose |
|---|---|---|
| `GET /api/me` | signed in | the user and their `libraryId` (creates the library on first use; 503 if keys are set up but the master key is unusable) |
| `GET /api/admin/audit-log?limit=` | owner (fresh session) | newest audit entries (written by both services) |

Every `POST`, `PUT`, `PATCH` and `DELETE` must send `X-OpenPhotos-CSRF: 1` (a middleware with no
path filter); requests whose `Sec-Fetch-Site` is `cross-site` or `same-site` are refused. The auth
service applies the same rule to its routes.

### Settings

| Variable | Default | Meaning |
|---|---|---|
| `BETTER_AUTH_SECRET` | unset | The auth service's cookie-signing secret (32+ characters). Required in production; without it every cookie is refused |
| `OPENPHOTOS_COOKIE_SECURE` | `true` | `false` only for plain-http development (refused in production) |
| `OPENPHOTOS_SESSION_MAX_DAYS` | `90` | Absolute session lifetime (also enforced by the auth service) |
| `OPENPHOTOS_ELEVATED_SESSION_HOURS` | `12` | Maximum session age for owner and admin routes |
| `OPENPHOTOS_FORWARDED_ALLOW_IPS` | `127.0.0.1` | Proxies trusted for `X-Forwarded-For` (passed to uvicorn) |

### Database connection

`OPENPHOTOS_DATABASE_URL` (`postgresql+psycopg://user:password@host:5432/db`) reaches every client
the same way: the SQLAlchemy engines, the LISTEN connections, Alembic, and `pg_dump`/`pg_restore`
(as `PGSSL*` variables). TLS follows libpq: `sslmode=require` encrypts without checking the
certificate; `sslmode=verify-full` checks the chain and the host name. Without `sslrootcert`, a
verifying mode uses the system CA bundle (`SSL_CERT_FILE`, set in the image to
`/etc/ssl/certs/ca-certificates.crt`), not libpq's `~/.postgresql/root.crt`; `sslrootcert=<file>`
names another CA. Managed Postgres (PlanetScale): use `sslmode=verify-full` and the direct port
5432. Nothing needs a superuser: migrations run as the database's owner role and create no
extension.

| Variable | Default | Meaning |
|---|---|---|
| `OPENPHOTOS_DB_POOL_SIZE` | `5` (worker: `OPENPHOTOS_WORKER_MAX_CONCURRENCY` + 2) | Pooled connections per process |
| `OPENPHOTOS_DB_MAX_OVERFLOW` | `5` | Extra connections above the pool under load |
| `OPENPHOTOS_DB_POOL_TIMEOUT_SECONDS` | `30` | Wait for a free connection before failing |
| `OPENPHOTOS_DB_POOL_RECYCLE_SECONDS` | `1800` | Retire connections older than this (idle timeouts in between) |

A request never waits for a second connection while it holds one, nor for a lock whose holder has yet
to get one: with every connection in such hands, all of them would wait until the timeout. It passes
its session on (`StoreProvider.get(db)`), or gives its connection back first
(`tests/auth/test_one_connection.py`).

A connection that was idle for 10 s is checked before use, and the API and the worker keep their extra
connections open instead of making them anew. Each API and worker process also holds one
LISTEN connection of its own. The auth service has its own pool (`OPENPHOTOS_AUTH_DB_POOL_MAX`,
default 5, auth/README.md).

## Object storage

All bucket access goes through the async `ObjectStore` protocol in
`src/openphotos/storage/protocol.py` (design: `docs/product-plan/03-architecture.md` section 4).

| Piece | Purpose |
|---|---|
| `protocol.py`, `types.py` | `ObjectStore`, `ObjectInfo`, `ByteRange`, `Page`, `PartRef` |
| `errors.py` | `NotFound`, `PreconditionFailed`, `PermissionDenied`, `StorageUnavailable`, `Throttled`, `NotSupported`, `InvalidKey`, `InvalidRange`, `InvalidPart`, `SizeMismatch` |
| `keys.py` | Key rules, validated for every adapter: no leading or trailing slash, no empty, `.` or `..` segment, characters `A-Za-z0-9._~-=@+,`, at most 1024 bytes |
| `file.py` | `FileStore`: local directory, atomic writes, Windows-safe. Tests and development only; `create_store` refuses it when `OPENPHOTOS_ENVIRONMENT=production` |
| `memory.py` | `MemoryStore`: dict-backed, for unit tests |
| `retry.py` | `retry_async` and `RetryPolicy`: exponential backoff for errors with `retryable = True` |
| `s3.py` | `S3Store`: AWS S3, SeaweedFS, MinIO, Cloudflare R2, Backblaze B2 and other S3-compatible services, on `aiobotocore` |
| `gcs.py` | `GCSStore`: Google Cloud Storage, on `gcloud-aio-storage`; multipart uploads are emulated with compose |
| `factory.py` | `create_store(settings)` |

Settings: `OPENPHOTOS_STORAGE_PROVIDER` (`file`, `s3` or `gcs`),
`OPENPHOTOS_STORAGE_FILE_ROOT` (default `./data/objects`), `OPENPHOTOS_ENVIRONMENT`.

### S3 and S3-compatible storage

Set `OPENPHOTOS_STORAGE_PROVIDER=s3` and:

| Variable | Meaning |
|---|---|
| `OPENPHOTOS_STORAGE_S3_BUCKET` | Bucket name (required; it must already exist) |
| `OPENPHOTOS_STORAGE_S3_PREFIX` | Optional key prefix, for example `openphotos/`, to share a bucket |
| `OPENPHOTOS_STORAGE_S3_ENDPOINT_URL` | Leave unset for AWS; set for SeaweedFS, MinIO, R2, B2 and others. No credentials in the URL |
| `OPENPHOTOS_STORAGE_S3_REGION` | Region, for example `eu-west-1`. Use `auto` for R2 |
| `OPENPHOTOS_STORAGE_S3_ACCESS_KEY_ID`, `OPENPHOTOS_STORAGE_S3_SECRET_ACCESS_KEY` | Static credentials (`SecretStr`, never logged or shown in reprs). Set both or neither; unset uses the AWS default chain (environment, shared config, instance or task role) |
| `OPENPHOTOS_STORAGE_S3_PATH_STYLE` | `true` for SeaweedFS, MinIO and most self-hosted servers (`http://host:8333/bucket/key`) |
| `OPENPHOTOS_STORAGE_S3_CHECKSUM_MODE` | `when_supported` (the SDK default) or `when_required`. Unset: `when_required` for Cloudflare R2 endpoints (host ending in `.r2.cloudflarestorage.com`), `when_supported` for everything else |

```sh
# AWS
OPENPHOTOS_STORAGE_PROVIDER=s3
OPENPHOTOS_STORAGE_S3_BUCKET=my-openphotos
OPENPHOTOS_STORAGE_S3_REGION=eu-west-1

# SeaweedFS (or any self-hosted S3 server)
OPENPHOTOS_STORAGE_PROVIDER=s3
OPENPHOTOS_STORAGE_S3_BUCKET=openphotos
OPENPHOTOS_STORAGE_S3_ENDPOINT_URL=http://seaweedfs:8333
OPENPHOTOS_STORAGE_S3_PATH_STYLE=true
OPENPHOTOS_STORAGE_S3_ACCESS_KEY_ID=...
OPENPHOTOS_STORAGE_S3_SECRET_ACCESS_KEY=...
```

**Checksum note (verify per provider).** Since botocore 1.36, requests carry CRC checksums by
default (`when_supported`). Some S3-compatible services reject them: Cloudflare R2 and Backblaze B2
have done so, as have older MinIO releases. If uploads fail with `XAmzContentSHA256Mismatch`,
`InvalidRequest` or `NotImplemented` errors, set `OPENPHOTOS_STORAGE_S3_CHECKSUM_MODE=when_required`.
This is flagged "verify": per-provider behaviour changes between provider releases and has not been
confirmed against B2 here. CI runs SeaweedFS with the default.

**Cloudflare R2 gets `when_required` by default.** When no checksum mode is set (the environment
variable unset, or no `checksumMode` in the wizard request) and the endpoint's host ends in
`.r2.cloudflarestorage.com` (including the `.eu.` and `.fedramp.` jurisdiction hosts), the server
uses `when_required` (`resolve_checksum_mode` in `storage/s3.py`). An explicit mode always wins, and
connections saved before this default keep the mode they stored. Integrity does not rely on these
checksums: originals and derivatives are AEAD-encrypted and authenticated when read back. The
`Storage cloud conformance` workflow runs the conformance suite and the wizard's checks against a
real R2 bucket with the mode unset, when the `OPENPHOTOS_CLOUD_R2_*` secrets exist. R2 setup step
by step: [docs/deploy-cloudflare.md](../docs/deploy-cloudflare.md).

Behaviour worth knowing: streams of unknown length upload as multipart with 8 MiB parts, so memory
use is bounded by one part (large declared sizes get bigger parts to stay under 10,000 parts; an
unknown-length stream is capped at 80 GiB). Each part is retried on its own, and a failed stream
aborts its upload. A single server-side `copy` is limited to 5 GiB by S3 (multipart copy is not
implemented). Incomplete multipart uploads linger until aborted, so add a bucket lifecycle rule
"abort incomplete multipart uploads after 7 days".

Least-privilege IAM policy for one bucket (replace `BUCKET`; if you set a prefix, restrict the
object ARNs to `BUCKET/openphotos/*` and add the `s3:prefix` condition on `ListBucket`):

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": ["s3:ListBucket", "s3:ListBucketMultipartUploads"],
      "Resource": "arn:aws:s3:::BUCKET"
    },
    {
      "Effect": "Allow",
      "Action": [
        "s3:GetObject",
        "s3:PutObject",
        "s3:DeleteObject",
        "s3:AbortMultipartUpload",
        "s3:ListMultipartUploadParts"
      ],
      "Resource": "arn:aws:s3:::BUCKET/*"
    }
  ]
}
```

Tests: `tests/storage/test_s3store.py` runs the conformance suite twice. `TestS3StoreOnMoto` uses
`moto` in server mode on a free port (no Docker; a few moto emulation gaps are strict xfails with
reasons). `TestS3StoreOnRealServer` runs against SeaweedFS in CI or any bucket you point it at, and
skips when `OPENPHOTOS_TEST_S3_BUCKET` is unset (CI sets `OPENPHOTOS_REQUIRE_S3=1` so it cannot
skip). Locally:

```sh
docker compose -f compose.dev.yml up -d seaweedfs   # S3 on http://127.0.0.1:8333
export OPENPHOTOS_TEST_S3_ENDPOINT=http://127.0.0.1:8333 OPENPHOTOS_TEST_S3_BUCKET=openphotos-ci \
  OPENPHOTOS_TEST_S3_ACCESS_KEY=openphotos OPENPHOTOS_TEST_S3_SECRET_KEY=openphotos-dev-only \
  OPENPHOTOS_TEST_S3_PATH_STYLE=1   # create the bucket first (boto3 create_bucket or any S3 client)
```

The `Storage cloud conformance` workflow runs the same class against AWS S3 and Cloudflare R2 weekly
and on demand when the `OPENPHOTOS_CLOUD_S3_*` or `OPENPHOTOS_CLOUD_R2_*` repository secrets exist,
and skips otherwise.

```python
store = create_store(get_settings())
await store.put("o/ab/<uuid>", data, content_type="image/jpeg")
async for chunk in await store.get("o/ab/<uuid>", byte_range=ByteRange(0, 1023)):
    ...
```

### Google Cloud Storage

Set `OPENPHOTOS_STORAGE_PROVIDER=gcs` and:

| Variable | Meaning |
|---|---|
| `OPENPHOTOS_STORAGE_GCS_BUCKET` | Bucket name (required; it must already exist) |
| `OPENPHOTOS_STORAGE_GCS_PREFIX` | Optional object-name prefix, for example `openphotos/`, to share a bucket |
| `OPENPHOTOS_STORAGE_GCS_CREDENTIALS_JSON` | The service-account key document, inline (`SecretStr`, never logged or shown in reprs) |
| `OPENPHOTOS_STORAGE_GCS_CREDENTIALS_FILE` | Path to the service-account key file. Use this or the inline JSON, not both |
| `OPENPHOTOS_STORAGE_GCS_ENDPOINT_URL` | For an emulator such as fake-gcs-server only (`http://host:4443`). It turns authentication off |

With neither credential setting, Application Default Credentials are used: `GOOGLE_APPLICATION_CREDENTIALS`,
`gcloud auth application-default login`, or the attached service account on Compute Engine, GKE and Cloud Run.
A key file that exists but is not valid JSON is refused instead of falling back to another source.

```sh
OPENPHOTOS_STORAGE_PROVIDER=gcs
OPENPHOTOS_STORAGE_GCS_BUCKET=my-openphotos
OPENPHOTOS_STORAGE_GCS_CREDENTIALS_FILE=/run/secrets/gcs-key.json
```

**Library and multipart.** `GCSStore` uses `gcloud-aio-storage` (MIT): native async on aiohttp, so no
thread pool, and it reuses the HTTP stack that `aiobotocore` already brings. It speaks only the JSON
API. The JSON API has no S3-style multipart upload, so the protocol's multipart calls are emulated
with compose: each part is a temporary object `<prefix>!mpu/<upload id>/p<number>` (any order,
concurrent, re-uploading a number replaces it), and `complete_multipart` composes them into the
target 32 at a time through intermediate composites, then deletes the temporary objects. The target
appears only when the last compose succeeds. Composite objects may have any number of components.
The GCS XML multipart API (S3-compatible, needs HMAC keys or a bearer token on a second protocol, and
is not emulated by fake-gcs-server) was not used because it could not be tested in CI. Because
composites carry no MD5, an ETag is the object generation, and a part's ETag is the MD5 of its bytes.
The `!` in the temporary area makes the names invalid as keys, so `list` never shows them and user
keys cannot collide with them. Abandoned uploads leave objects behind, so add a lifecycle rule that
deletes them (replace the prefix if you set `OPENPHOTOS_STORAGE_GCS_PREFIX`):

```json
{"rule": [{"action": {"type": "Delete"},
           "condition": {"age": 8, "matchesPrefix": ["!mpu/"]}}]}
```

```sh
gcloud storage buckets update gs://BUCKET --lifecycle-file=lifecycle.json
```

Also worth knowing: GCS has no batch delete in the JSON API, so `delete` issues one request per key
with bounded concurrency; `put` of up to 32 MiB of bytes (and any stream shorter than one 8 MiB part)
is a single request; there are no suffix ranges; `presign_get` and `presign_put` return V4 signed URLs
when the credentials contain a private key (a service-account key) and raise `NotSupported` otherwise
(ADC on a VM, user credentials, an emulator). `presign_put(..., content_type=...)` signs the lower-cased
type and the uploader must send exactly that `Content-Type`. The recommended settings in the GCS
console are uniform bucket-level access, public access prevention enforced, and no object versioning.

**Least-privilege IAM.** Grant the service account a role on the bucket (not the project). The
predefined `roles/storage.objectUser` ("Storage Object User") on the bucket is enough. A custom role
needs exactly these permissions:

| Permission | Used for |
|---|---|
| `storage.objects.get` | `get`, `head`, `copy` (source), compose (sources) |
| `storage.objects.create` | `put`, `copy` (destination), upload parts, compose (destination) |
| `storage.objects.delete` | `delete`, clean-up of temporary parts, and replacing an existing object |
| `storage.objects.list` | `list`, `list_page`, finding the parts of an upload |

`storage.objects.update` is not needed. Bucket-level permissions such as `storage.buckets.get` are not
needed by the adapter (the bucket connection wizard, OP-016, will add its own checks).
Signing URLs locally needs no extra permission. Do not grant `roles/storage.admin` or
`roles/storage.objectAdmin`.

Tests: `tests/storage/test_gcsstore.py` runs the conformance suite against `MiniGCS`
(`tests/storage/mini_gcs.py`, a small in-process fake of the JSON API, no Docker needed) and against
a server you point it at: fake-gcs-server in CI, or a real bucket. The latter skips when
`OPENPHOTOS_TEST_GCS_BUCKET` is unset (CI sets `OPENPHOTOS_REQUIRE_GCS=1`). Locally:

```sh
docker compose -f compose.dev.yml --profile gcs up -d fake-gcs   # http://localhost:4443
curl -X POST -H 'Content-Type: application/json' -d '{"name":"openphotos-ci"}' \
  'http://localhost:4443/storage/v1/b?project=dev'
export OPENPHOTOS_TEST_GCS_ENDPOINT=http://localhost:4443 OPENPHOTOS_TEST_GCS_BUCKET=openphotos-ci
```

For a real bucket, leave the endpoint unset and set `OPENPHOTOS_TEST_GCS_BUCKET` and
`OPENPHOTOS_TEST_GCS_CREDENTIALS_FILE`. The `Storage cloud conformance` workflow does this weekly and
on demand when the `OPENPHOTOS_CLOUD_GCS_BUCKET` and `OPENPHOTOS_CLOUD_GCS_CREDENTIALS` repository
secrets exist, and skips otherwise.

### Conformance suite

`tests/storage/conformance.py` holds `ObjectStoreConformance`, a class of async tests that pins down
the behaviour every adapter must share (round trips, streaming, ranges, delete, listing and
pagination, copy, multipart, overwrite, key validation). To test an adapter, subclass it and
provide a `store` fixture:

```python
class TestMyAdapter(ObjectStoreConformance):
    @pytest.fixture
    def store(self):
        return MyAdapter(...)
```

Each test works under its own random key prefix, so the suite can run against a shared bucket.
`test_filestore.py` and `test_memorystore.py` are the reference examples.

## Keys, recovery kit and backups

Design: `docs/design/encryption.md` sections 4.3 and 5 (OP-019). Code: `src/openphotos/keys/`
(lifecycle), `src/openphotos/backups/` (database backups), `api/keys.py`, `api/keygate.py` and
`cli.py`. The crypto primitives and the OPHE object format are in `src/openphotos/crypto/` (OP-018).

### Master key file and recovery kit

The master key lives in one file, `OPENPHOTOS_MASTER_KEY_FILE`, which holds the recovery kit
(`OPK1-` and 12 groups of 5 Base32 characters, with a checksum) and comment lines. The key never
goes into Postgres or the bucket; Postgres holds only library and system keys wrapped under it.

**External key mode** (`OPENPHOTOS_MASTER_KEY`, CF-2; design `docs/design/cloudflare-native.md`
section 4). On a platform with no persistent disk (Cloudflare Containers) the key is a secret made
before deploy:

```bash
docker run --rm --network none openphotos-server:local openphotos keys init
```

`keys init` needs no database, bucket or network. It prints the key id, the recovery kit (which is
the key) with its groups numbered, a warning, and last the line
`OPENPHOTOS_MASTER_KEY=OPK1-...`: that value goes into the secret store (for example
`wrangler secret put OPENPHOTOS_MASTER_KEY`) for both the api and the worker. The value is the kit
string, so its checksum refuses a wrong, truncated or garbled secret at start (`master_key_damaged`)
instead of using it. `openphotos keys check` validates `OPENPHOTOS_MASTER_KEY` (or the key file)
and prints only the key id; `keys init | openphotos keys check --stdin` checks a value without
putting it in the environment. Both exit 2 on a bad value and never print it.

In this mode setup registers the configured key instead of making one: `POST /api/admin/keys/setup`
answers 201 with `kit: null`, `keyFile: null`, `external: true`; nothing is written. The owner then
confirms two groups of the kit `keys init` printed, as usual. `GET /api/admin/keys` reports
`keySource: "environment"` and `diskEncryptionAckRequired: false` (there is no key file, and the
key directory checks do not apply). `keys restore-file` answers 409 `master_key_external`, and so does
starting a rotation until the new key is in `OPENPHOTOS_MASTER_KEY_NEXT` (see "Master-key rotation").
Setting `OPENPHOTOS_MASTER_KEY` and `OPENPHOTOS_MASTER_KEY_FILE` together is a startup error:
the API and the worker exit with code 3 before serving (`master_key_conflict`).

First run (after the owner account exists):

1. `POST /api/admin/keys/setup` or `openphotos keys setup` creates the instance id, the master
   key and system key v1, writes the key file (created with `O_EXCL`, mode 0600, fsynced; on
   Windows POSIX permissions do not apply and a warning is logged: restrict the file's ACL
   yourself) and returns the kit **once** (`Cache-Control: no-store`). It is never shown again.
2. The owner writes the kit down and confirms it by typing two random groups, one from groups
   1-5 and one from 6-10 (`POST /api/admin/keys/confirm` or `openphotos keys confirm`). After five
   wrong attempts new groups are asked. Until confirmation, setup is not complete: routes that need
   keys (dependency `require_keys_ready`) answer 409 `setup_incomplete`, library keys are not
   created and backups refuse.
3. On confirmation every library gets its library key; libraries created later get one in the
   same transaction (`openphotos.auth.library.ensure_library`, on the user's first request: it
   takes the key-lifecycle lock and reads "set up" from the database, so it cannot slip past a
   confirmation, and it writes nothing if the master key is unusable). The bucket gets a copy of
   every key: see [Key copies in the bucket](#key-copies-in-the-bucket).

Every 182 days (`OPENPHOTOS_KIT_REMINDER_DAYS`) the status asks the owner to check the kit again
with a new challenge.

### Key copies in the bucket

Library and system keys are random. They exist, wrapped by the master key, in Postgres and as small
files in the bucket (`keys/lib/<library>/v<n>.<mkid>.json`, `keys/sys/v<n>.<mkid>.json`, next to
`meta/instance.json`). With the copies, the bucket and the recovery kit are enough to read every
original if the database is lost; without them they are not. So (`openphotos.keys.publish`,
`openphotos.keys.copies`):

* **Saving the bucket** in the wizard or on the storage page writes the copies and reads them back
  before the connection is saved. If that fails, nothing is saved: 503 `storage_keys_not_saved`, or
  409 `bucket_instance_mismatch` for a bucket that another OpenPhotos server uses.
* **An upload starts and completes only under a key whose copy is confirmed.** A missing copy (a new
  member, a rotated library key) is written on the spot. If the bucket does not take it, the upload
  is refused with 503 `key_copy_unavailable` and `Retry-After`; the client tries again by itself.
  A process remembers a confirmation for up to 5 minutes, and only for the same connection.
* **The worker job `key-copies`** reads back every copy every 15 minutes, once per server. It writes
  what is missing, replaces what is damaged and removes copies of retired keys and of older master
  keys. `POST /api/admin/storage/recheck`, `openphotos keys publish` and every backup do the same.
* **A copy is never replaced or deleted on a guess.** A copy that opens to a *different* key than the
  database's stays (`envelope_conflict`): photos may need it. Rotate that library's key to go on.
  Copies of keys the database does not know stay too: after restoring an older backup they may be
  the last ones. A master-key rotation copies them under the new key as well; the copy under the old
  key goes at the end of the rotation, and only if the new one opens.
* **Status:** `bucketKeys` in `GET /api/admin/keys`, on the storage page and in
  `openphotos keys status`: `ok`, `missing` (with a count), `error`, `overdue` (no check for two
  hours) or `unchecked`. It is kept in the setting `crypto.bucket_keys`.

**Another bucket.** The app lets you change the bucket only while no photo is stored; saving the new
one writes the copies there. The old bucket keeps its wrapped copies, which are of no use without the
master key. If you point `OPENPHOTOS_STORAGE_*` at another bucket (after copying the objects), the
first upload of each library and the next `key-copies` run write the copies there.

### Startup checks (fail closed)

The API and the worker check the key state at start (`GET /api/admin/keys` shows it):

| Status | Meaning | API |
|---|---|---|
| `setup_required` | No instance, and no key or an external key (`OPENPHOTOS_MASTER_KEY`) configured | Runs; key setup is open to the owner |
| `kit_unconfirmed` | Key set up, kit not confirmed yet | Runs; key-dependent routes answer 409 |
| `ready` | Key file matches the database (MKID and the system-key canary) | Runs |
| `master_key_missing` | The database has an instance but the key file is absent | Key-error mode |
| `master_key_damaged` | The file is unreadable or not one valid kit line (checksum) | Key-error mode |
| `master_key_mismatch` | The file holds another master key (MKID differs). A new key is never created silently | Key-error mode |
| `master_key_unregistered` | A key file is configured but the database has no instance (for example a fresh database next to an old key file) | Key-error mode |
| `master_key_conflict` | Both `OPENPHOTOS_MASTER_KEY_FILE` and `OPENPHOTOS_MASTER_KEY` are set | Key-error mode |
| `master_key_permissions` | The file is readable by group or others (POSIX) | Key-error mode |
| `keystore_auth_failed` | The MKID matches but the system key does not unwrap (tampered rows or key) | Key-error mode |
| `keystore_unavailable` | The database could not be read, or gave no connection within 10 s; re-checked every 5 s | Runs; key operations refuse |

In key-error mode every `/api` route answers 503 `{"detail": {"code", "message"}}` and
`/api/health` answers 503 `{"status": "key_error", "code", "message", "version"}`, so the cause
is visible without logs. The worker exits with code 3. Messages name MKIDs (public), never keys.

Until the status is `ready` the routes that read or write encrypted data (uploads, media,
downloads, library, shares, trash, usage) answer 409 `setup_incomplete`, so nothing can be
uploaded before the kit is confirmed. The worker claims jobs only at `ready` too (see "Running the
worker"). Key changes are announced with `NOTIFY openphotos_keys` when they commit (setup, kit
confirmation, master and library key rotation, a restored key file); the payload is the event
name only.

Unwrapped library and system keys are cached in memory for `OPENPHOTOS_KEY_CACHE_TTL_SECONDS`
(default 600) in a bounded LRU; an MKID change empties the cache.

A check runs beside the state in use (`Keyring.check`): requests and jobs keep the working key while
it reads the database, and its verdict replaces the state in one step. If the database fails during
a check, a key that works stays in use. The start of the web client asks for `GET
/api/admin/keys/state`, which tells `ready` from memory. The API checks first when a change was
announced since the last check, and, as long as its `LISTEN` connection (opened with the first
`/api/events` stream) is not up, when that check is more than a minute old. Any other status is
always checked first. `tests/auth/test_start_db.py` counts the database round trips of the start: 1
for `/api/me`, 1 for the state and at most 10 for the full status.

### Endpoints (owner only)

All are under `/api/admin/keys`, use `require_role("owner")` (with its 12-hour session rule) and
need the CSRF header on writes.

| Route | Purpose |
|---|---|
| `GET /api/admin/keys` | Status, MKID, kit confirmation and reminder dates, the open challenge, rotation state, `previousKeyFilePresent`, `diskEncryptionAck`, last backup and its warning, `bucketKeys` (the key copies in the bucket), `externalKeys` (key ids each process was started with) |
| `GET /api/admin/keys/state` | For the start of the app: `status`, `masterKeyId`, `keyFile` and `keySource` only, from memory when `ready` |
| `POST /api/admin/keys/setup` | First-run key setup; returns the kit once (201). External key mode: registers the configured key, `kit` is null |
| `POST /api/admin/keys/challenge` | The current kit challenge (two group numbers) |
| `POST /api/admin/keys/confirm` | `{"groups": ["ABCDE", "FGHIJ"]}`: confirm the kit |
| `POST /api/admin/keys/rotation` | Prepare a master-key rotation; returns the new kit once (201). External key mode: takes the key in `OPENPHOTOS_MASTER_KEY_NEXT`, `kit` is null |
| `POST /api/admin/keys/rotation/confirm` | Confirm two groups of the new kit and commit the rotation |
| `DELETE /api/admin/keys/rotation` | Abandon a prepared rotation |
| `POST /api/admin/keys/rotation/finish` | Delete what only the old kit opens. External key mode: refused until every process was started with the new key alone |
| `GET`, `POST /api/admin/keys/repair` | Only while the status is `master_key_mismatch`: replace the keys of a database restored outside OpenPhotos with the bucket's copies |
| `POST /api/admin/keys/rotation/cleanup` | Delete the previous key file after a rotation |
| `POST /api/admin/keys/libraries/{id}/rotate` | New library-key version |
| `PUT /api/admin/keys/acknowledgements` | `{"diskEncryption": true}`: the owner confirms the host uses disk encryption |

### CLI

`uv run openphotos ...` (or `openphotos` in the image) uses the same settings as the server.
Kits are read without echo; the kit is printed only by `setup` and `rotate`.

```
openphotos keys init               # new key for OPENPHOTOS_MASTER_KEY; no database or network
openphotos keys check [--stdin]    # validate a key value; prints only the key id
openphotos keys status | setup | confirm | rotate [--abandon] | finish | cleanup
openphotos keys repair             # after the database host restored an older copy of the database
openphotos keys rotate-library <library-id>
openphotos keys restore-file       # rewrite a lost key file from the typed kit (MKID is checked)
openphotos keys publish            # confirm and repair the key copies in the bucket
openphotos backup create [--kind daily|weekly] [--no-prune]
openphotos backup list [--bucket] | prune
openphotos backup restore [--backup ID] [--database-url-file PATH] [--key-file PATH]
openphotos recover --out DIR [--key-file PATH] [--jobs N]   # the files alone; no database
```

### Master-key rotation

No object is rewritten: only the wrapped library and system keys change. Settings > Keys leads the
owner through it (`src/pages/admin/KeysPage.tsx`); the CLI does the same. The states and the reasons
for their order are in `openphotos/keys/rotation.py` and design 5.4.

1. Prepare. With a key file the new key is written to `<key file>.next` and its kit is shown once.
   With an external key the new key is the one in `OPENPHOTOS_MASTER_KEY_NEXT`, on the api **and** the
   worker (`worker_key_old` until the worker has it). The instance keeps running on the old key.
2. Confirm two groups of the new kit. Every library and system key is wrapped under the new key,
   copied to the bucket and read back. Then one transaction under the advisory lock adds the new
   rows, reseals the bucket credentials and records the new MKID and its confirmed kit. If the
   bucket does not answer, nothing changes (503; `rotation_needs_bucket` if it cannot be opened).
3. Key file: `<key file>` becomes `<key file>.prev` and `.next` becomes the key file. External key:
   processes go on with the second secret; the owner makes it the main one and deletes the second.
   Until step 4 **both kits** open the bucket.
4. Finish: the copies under the new key are read back once more, then the old copies and rows are
   deleted. With a key file this follows by itself. With an external key the owner starts it.
5. `.prev` stays until `keys cleanup` (or `POST .../rotation/cleanup`) deletes it; another rotation
   is refused until then. Delete it once the new kit is stored safely.

A crash at any point is repaired at the next start (`tests/keys/test_external_rotation.py` stops the
process at every write and every bucket call). Backups are not rewritten: a backup from before opens
with the new kit, because the system key has a copy under it.

The system key itself is not replaced by a rotation, and neither are the library keys (OP-071, OP-067).

### Library-key rotation

`POST /api/admin/keys/libraries/{id}/rotate` creates version v+1 as `active`, marks the older
active version `retiring`, sets `libraries.key_version` and publishes the envelope (if that fails,
uploads wait until it worked). New writes use v+1 at once; objects under older versions still decrypt. The re-encryption job that moves old
objects to the new version (design 5.6 step 2) is not implemented yet (`schedule_rekey` is a stub,
`TODO(OP-067)`), so retiring versions are never retired for now.

### Recovering the files without a server

`openphotos recover --out DIR` (`openphotos/recovery/`) writes every original to a folder, decrypted and
checked. It needs the bucket (`OPENPHOTOS_STORAGE_*`; read access is enough) and the recovery kit, and no
database. Steps for users: [docs/deploy-cloudflare.md, section 23](../docs/deploy-cloudflare.md#23-get-your-files-back-without-the-site).

* The kit comes from `OPENPHOTOS_MASTER_KEY(_FILE)`, `--key-file` or a prompt without echo; there is no
  option for the value itself. It and the bucket credentials are not printed, logged or written.
* Names, dates and albums come from the newest backup that is good. `pg_restore` turns it into text, and
  the few columns needed go into a SQLite file in a temporary folder. Damaged backups are skipped and
  named; a lost connection stops the run rather than using an older one. Without a backup, files are named
  by the first 16 digits of their SHA-256, with an ending from their content and the month from their
  metadata.
* Each person has a folder with the layout of an export. Trashed files are in `trash/`; those deleted for
  good are left out. Without a backup nobody can tell those apart, and there are no sidecars. Objects the backup does not know (uploaded later) are recovered as well, and one
  whose content is that of a missing or damaged file takes its place.
* A file gets its name only after all of it was authenticated and, with a backup, its SHA-256 matched.
  `DIR/.openphotos-recover/` has the list of finished files and the partial ones, so a stopped run goes on
  with the same command. Existing files are never overwritten.
* The bucket is behind a wrapper that has no writes (`ReadOnlyStore`).
* `DIR/RECOVERY-REPORT.txt` names each file that could not be recovered, with the reason.

Exit codes: 0 nothing is missing; 1 finished, but something is missing, damaged, or no backup could be read
although there are some; 2 it had to stop (`access_denied`, `connection_lost`, `disk_full`,
`master_key_mismatch`, `no_keys_in_bucket`, `output_*`); 130 stopped with Ctrl+C.

### Encrypted database backups

The worker makes one every day (job `backup`, `openphotos/jobs/backup.py`), on every deployment and with
nothing to set up. It looks once an hour, once per server however many workers run, and does nothing
unless one of these is true (`backups.service.backup_due`):

* the last good backup is about a day old (`backup.last_success_at`) or is no longer in the bucket;
* it is at least 6 hours old, at least 25 different photos and albums are new or changed since it was
  begun (`library_changes`, and photos put into albums), and the last change was at least 30 minutes ago.

One count covers new photos, albums, favorites, dates and places, whoever made the change, and a photo
that the worker processes in ten steps counts once. Waiting for a quiet half hour keeps it from saving
half an import and then waiting 6 hours for the rest; changes that never pause are in the daily one.

So there is no fixed time to miss: a worker that was asleep, restarted or down makes the
backup when it is next up, and one made by hand counts. The backup takes one job slot and one
database connection; uploads do not wait for it. A failed one is retried after 30 s, 60 s and 120 s, then
every hour.

`backup create` (`openphotos backup create`, or the job) runs `pg_dump --format=custom --no-password`
(no shell; the password and connection settings go to the child in `PG*` variables built from
`OPENPHOTOS_DATABASE_URL`, and the child gets no `OPENPHOTOS_*` variables; of the vector tables only the
structure, since their rows are made again), streams its output through
the OPHE encryptor (role `DB_BACKUP`, KEK = system key, owner = instance id, object id = backup id) and
uploads it to `backups/<backup id>`. Plaintext never touches the disk. A row in `db_backups` (migration
0004) records the key, sizes, header and kind, and `backup.last_success_at` is set. A failed or non-zero
`pg_dump` aborts the upload and leaves no object and no row.

**What is in it:** the database schema OpenPhotos lives in (`current_schema()`, normally `public`), with
accounts, albums, tags, dates, places, wrapped keys and the sealed bucket connection. Other schemas,
extensions and event triggers are left out: on a hosted database they belong to the provider, and
an ordinary role can neither read nor recreate them. Photos are not in it; they are in the bucket.

**Status:** `backup` in `GET /api/admin/keys` (`openphotos/backups/health.py`), shown on Admin > Storage
and by `openphotos keys status`: `state` is `ok`, `none` (none yet), `failing` (with `problem`, `detail`
and `failedAt`, kept in the setting `backup.failure` until the next success) or `overdue` (no good
backup for `OPENPHOTOS_BACKUP_WARN_HOURS`, 48). `problem` is one of:

| Code | Meaning |
|---|---|
| `postgres_version_unsupported` | There are no client tools for the database's major version; `detail` names both. Update OpenPhotos |
| `pg_tools_missing` | `pg_dump` or `pg_restore` is not where the settings say |
| `pg_tool_failed` | `pg_dump` failed; `detail` is the end of its output |
| `database_unreachable`, `storage_unavailable` | The database or the bucket did not answer |
| `backup_timed_out` | Not finished after two hours |
| `envelope_missing`, `envelope_conflict`, ... | The key that protects backups has no good copy in the bucket ([Key copies](#key-copies-in-the-bucket)) |

**Since the last backup:** `backup.photosSince` in the same answer is the number of photos and videos
added after the last good backup was begun, of everyone and without those in the trash.

Retention after each backup (or `backup prune`) keeps the newest `OPENPHOTOS_BACKUP_KEEP_WEEKLY` (8) weekly
copies, the newest daily copy of each of the last `OPENPHOTOS_BACKUP_KEEP_DAILY` (14) other days that have
one, and every copy of the last 7 days (of `KEEP_DAILY` days, if fewer). It counts days, so several
backups on one day do not push out the older days. A backup is weekly when no weekly one exists from the
last 7 days. `backup create`,
`list --bucket`, `prune` and `keys publish` use the bucket connection saved in the setup wizard (else the
`OPENPHOTOS_STORAGE_*` settings), like the API and the worker.

Restore into an empty database works on any computer with the image, the bucket settings and the kit
(step by step: [docs/deploy-cloudflare.md, section 22](../docs/deploy-cloudflare.md#22-backups-and-restore)):

1. Create an empty database of the same major version of PostgreSQL or a newer one, and set
   `OPENPHOTOS_DATABASE_URL` to it, or write its URL into a file for `--database-url-file`. It contains a
   password, so it is not taken from the command line.
2. Set `OPENPHOTOS_MASTER_KEY` to the kit, or write the kit into a key file (one line, mode 0600, with a
   text editor rather than the shell history) and set `OPENPHOTOS_MASTER_KEY_FILE` or pass `--key-file`.
3. Set the bucket (`OPENPHOTOS_STORAGE_*`). `openphotos backup list --bucket` now shows the backups; it
   needs neither the database nor the kit.
4. `openphotos backup restore [--backup ID]`. It reads `meta/instance.json`, unwraps the backup's
   system key from the bucket envelope for the kit's MKID (during a rotation both kits have one),
   refuses a database that is not empty
   (what belongs to the hosting provider does not count),
   and streams the decrypted dump into
   `pg_restore --single-transaction --exit-on-error --no-owner --no-privileges`. An
   authentication failure kills `pg_restore` before the end of input, so nothing is committed
   (`backup_auth_failed`). If the dump predates a master-key rotation, its key rows are replaced
   by the bucket envelopes for the current key; stored bucket credentials sealed under the old key
   are cleared and must be entered again.
5. Run `alembic upgrade head` if the server is newer than the backup, then start it.

Photos uploaded after the backup are in the bucket but unknown to the restored database. No clean-up
deletes them: an original without a row is only reported ([Orphan sweep](#orphan-sweep)). The restore also
notes the time in between (`backup.restores`), so that thumbnails and other derivatives written in it, or
within a day of either end, are kept as well (`openphotos/backups/restores.py`).

**The database host's own restore** (PlanetScale, a volume snapshot) puts an older copy back without
OpenPhotos knowing. Originals are safe for the same reason. The sweep notices it when the bucket has a
database backup that `db_backups` does not list, keeps the derivatives of that time, and says so in **Admin >
Storage**.

`OPENPHOTOS_PG_DUMP_PATH` and `OPENPHOTOS_PG_RESTORE_PATH` choose the binaries. They must have the major
version of the server they talk to: older tools refuse a newer server, and a newer `pg_restore` writes
settings (`transaction_timeout` from 17) that a 16 server rejects. `{major}` in the path is replaced by
that version. The image installs `postgresql-client-16`, `-17` and `-18` from the PostgreSQL apt
repository (pinned versions, signing key vendored in `docker/apt.postgresql.org.asc`) and sets both to
`/usr/lib/postgresql/{major}/bin/...`; the build fails if one is missing.

### Compromise response

| What may have leaked | Do this |
|---|---|
| Bucket credentials | Revoke them at the provider, enter new ones, run the storage check and compare the bucket listing with `stored_objects` for deletions. No key change is needed: the content stays confidential. |
| An encrypted backup or a copy of the bucket | Nothing cryptographic. Consider rotating the bucket credentials. |
| A plaintext database copy without the key file | Treat metadata, embeddings and face vectors as disclosed (you may have to tell the people concerned). Rotate bucket credentials as a precaution. The keys in the copy are wrapped. |
| The key file or the recovery kit | Rotate the master key (`openphotos keys rotate`), store the new kit, run `keys cleanup`, then rotate every library key and rotate the bucket credentials. **Limit:** until the re-encryption job exists (OP-067), objects written before the library rotation stay under the old library keys, which anyone holding the old master key and an old copy of the wrapped keys (an old database dump, old envelopes) can unwrap. Delete old backups and old bucket versions you control. |
| A library key (for example from a memory dump) | Rotate that library's key (same re-encryption limit). |
| The running host | Rebuild it from clean images, then do everything in the key file row, revoke all sessions and reset passwords, and treat all metadata as disclosed. |
| A malicious operator | No technical remedy: members should assume the operator can read everything. |

Every key operation (setup, kit confirmation and failure, rotation steps, library key creation and
rotation, key file restore, backup create and restore) is written to the audit log with the actor
and the MKID or key version. Key material never is.

### Operator duties

1. **Put the Postgres volume, scratch directories, swap and the key file on an encrypted disk**
   (LUKS, FileVault, BitLocker). The server cannot check this; the owner records it with
   `PUT /api/admin/keys/acknowledgements`, and the status keeps reminding until then.
2. **Keep the key file out of the same backup as the database**, unless that backup is encrypted
   with a different secret. A host backup with both, plus the bucket, is everything.
3. **Keep the recovery kit offline**: on paper or in a password manager, never in the bucket,
   and never only on the server. Without the kit and the key file nobody can recover the photos.
4. Mount the key file read-only into the container where possible, owned by the account that runs
   OpenPhotos, mode 0600. On a host with a disk prefer `OPENPHOTOS_MASTER_KEY_FILE`; use
   `OPENPHOTOS_MASTER_KEY` where the platform has a secret store and no disk (external key mode).
5. **Do not publish the database port**; prefer a VPN-only deployment.
6. Plaintext `pg_dump` files made by hand are not encrypted. The built-in backup is.
7. Run a restore drill now and then: `backup restore` into a scratch database.

### Settings

| Variable | Default | Meaning |
|---|---|---|
| `OPENPHOTOS_MASTER_KEY_FILE` | unset | Path of the key file (required for key setup) |
| `OPENPHOTOS_MASTER_KEY` | unset | External key mode: the kit string from `openphotos keys init` (not with the file; both is a startup error) |
| `OPENPHOTOS_KEY_CACHE_TTL_SECONDS` | `600` | Lifetime of unwrapped keys in memory |
| `OPENPHOTOS_KIT_REMINDER_DAYS` | `182` | Interval of kit check reminders |
| `OPENPHOTOS_BACKUP_KEEP_DAILY` | `14` | Days with a daily backup kept |
| `OPENPHOTOS_BACKUP_KEEP_WEEKLY` | `8` | Weekly backups kept |
| `OPENPHOTOS_BACKUP_WARN_HOURS` | `48` | Warn when the last backup is older |
| `OPENPHOTOS_PG_DUMP_PATH`, `OPENPHOTOS_PG_RESTORE_PATH` | `pg_dump`, `pg_restore` | Client tools; `{major}` in the path is the server's major version |

Tests: `tests/keys/` runs every lifecycle test against an in-memory repository and, with a test
database, against Postgres; backups use a fake `pg_dump`/`pg_restore`.
`tests/keys/test_backup_postgres.py` does a real `pg_dump` -> bucket -> `pg_restore` round trip
into a fresh database, also with an ordinary role on a database that holds a provider's own objects, and
`tests/auth/test_backup_schedule_db.py` goes from the scheduled job to a working server on the restored
database. CI runs both on PostgreSQL 16, 17 and 18, with the service container's own tools and
`OPENPHOTOS_REQUIRE_PG_DUMP=1`.

## Jobs and the worker

Design: `docs/product-plan/03-architecture.md` section 9.5 (OP-022). Code: `src/openphotos/jobs/`
(`queue.py`, `registry.py`, `runner.py`, `builtin.py`), `worker.py`, `api/admin_jobs.py`. There is no
Redis: the queue is the `jobs` table (migration 0005), claimed with `FOR UPDATE SKIP LOCKED`.

### Queue semantics

| Rule | Behaviour |
|---|---|
| One job per `(asset_id, stage)` | `enqueue` on an existing pair never duplicates it. A live job keeps running; a queued one may get a better priority or an earlier `run_after`. A finished job is queued again only with `force=True` or when the recorded version differs from the new one. Jobs without an asset are not deduplicated. |
| Priority | Lower number first: `PRIORITY_FRESH` 10, `DERIVED` 20, `VIDEO` 22, `PREVIEW` 25, `ML` 30, `TILES` 35, `BACKFILL` 90. Ties go to the earliest `run_after`. A fresh upload therefore jumps ahead of a backlog re-index. |
| Claim | One statement: `UPDATE ... FROM (SELECT ... WHERE status='queued' AND run_after <= now ORDER BY priority, run_after FOR UPDATE SKIP LOCKED LIMIT n)`. Counts the attempt (`attempts + 1`), sets `locked_by` and `lease_expires_at`. |
| Lease | Default 10 minutes per stage (`lease=` on `@register`; use 2 hours for video). The worker extends it every third of its length while the handler runs. Completion, failure, heartbeat and release are fenced by `locked_by`, so a worker that lost its job cannot overwrite the new owner's result. A heartbeat that finds the job gone (reclaimed or cancelled) cancels the handler. |
| Reclaim | `reclaim_expired` (run by every worker every 30 s) returns `running` jobs whose lease ran out to `queued`, or to `dead` when the attempts are used up. |
| Retry | `max_attempts` defaults to 4: the first run and three retries. A failure waits 30 s, 60 s, 120 s ... (doubling, capped at 1 h) and records the error. After the last attempt the job is `dead` and keeps its error. A `PermanentError` skips the retries. |
| Dead letters | `dead` is the dead-letter state. `retry(job_id)` and `retry_dead(stage=None)` queue them again with a fresh budget. |
| Setup failures | A job that fails because the instance is not set up yet is not at fault and does not use an attempt: the keys are not `ready` (a `KeyLifecycleError` with a key-state code such as `setup_incomplete`, `keys_not_checked` or `master_key_changed`), or no bucket is connected yet (`StorageNotConfigured`: production, nothing saved by the wizard). `defer` puts it back after 10 s with the attempt refunded and `error` set to `waiting (keys_not_ready): ...` or `waiting (storage_not_configured): ...`; it never goes `dead` for this. Jobs that went dead for these reasons before (the error text says so; `dead_reason`) are queued again by `revive_setup_dead`, which the worker runs at start and whenever the keys become ready. |
| Cancel | `cancel(job_id)` and `cancel_for_asset(asset_id)` set `cancelled`; a running handler stops at its next heartbeat. |
| Versions | Each stage handler has a `version`. It is stored on the job when it succeeds (`jobs.model_version`). After changing a handler or model, call `rerun_stale(db, stage=...)`: succeeded and dead jobs recorded under another version go back to `queued` at backfill priority. `include_missing=True` also creates the job for every asset that has none (used when a feature is switched on). |

Queue functions take an `AsyncSession` and do not commit, so `enqueue` joins the caller's transaction
(an asset and its first jobs appear together). `now=` is a parameter everywhere, which is how the tests
drive leases and backoff. Every enqueue, retry and release sends `NOTIFY openphotos_jobs`.

### Adding a stage

```python
from openphotos.jobs import JobContext, PermanentError, register


@register("thumb", version="1", concurrency=4, timeout=120)
async def thumb(ctx: JobContext) -> None:
    asset_id = ctx.job.asset_id  # also ctx.job.payload, attempts, library_id
    original = await ctx.store.get(...)  # ObjectStore from storage.factory.create_store
    ctx.keyring.require_master()  # keys: the worker claims jobs only while they are ready
    await ctx.session.execute(...)  # the job's transaction
```

Add the module to `load_handlers()` in `jobs/registry.py`. The handler's session commits together
with the job being marked `succeeded` (and rolls back if the lease was lost), so its writes and its
completion are atomic. Handlers must be idempotent: a job can run again after a crash. Stage names
are lowercase letters, digits and hyphens; no migration is needed for a new stage. The built-in
`noop` and `selftest` stages (payload keys `sleep`, `fail_times`, `permanent`) are for tests and
smoke checks.

A stage that runs on a schedule needs an entry in `periodic_stages` (`jobs/periodic.py`). Such stages
are housekeeping: running one does not keep a worker up that may sleep (see
[Sleeping when idle](#sleeping-when-idle)). If a run did part of a longer task and more follows at the
next interval, call `ctx.did_work()`.

`quiet=True` is for work that nobody waits for: one such job at a time, and only while no upload,
thumbnail, preview, video or backup job is due. A handler that raises `NotWanted` ends its job as
`cancelled` and rolls back.

### Running the worker

```bash
uv run worker                 # or: uv run openphotos worker (same code)
```

* At start it runs the key checks (design 5.3). A refusal (missing, damaged or wrong master key,
  stored keys that fail authentication) logs the reason and **exits with code 3**, so a supervisor
  can tell a key problem from a crash. While Postgres is unreachable it waits and re-checks every
  5 s instead of exiting.
* It claims jobs only while the key status is `ready`: after the owner confirmed the recovery kit,
  not merely once the master key is loaded (`kit_unconfirmed`). In setup mode it runs and waits.
  It checks the keys again when the API announces a change (`LISTEN openphotos_keys`, on the same
  connection as the job notifications), when a job fails with a key error, every 5 s while not
  ready and every 30 s while ready (the backstop for a key file replaced or removed by hand). If
  the status leaves `ready` it stops claiming, logs why, and resumes when it is back; no restart is
  needed for setup, kit confirmation or a rotation. The re-check runs on a scratch keyring and
  swaps the result in, so jobs that are running keep their keys meanwhile.
* Setup failures do not burn attempts (see "Setup failures" above). The `orphan-sweep` succeeds
  without doing anything while no bucket is connected; `trash-sweep` needs the bucket
  only when something in the trash has expired.
* Wake-ups: a `LISTEN openphotos_jobs` connection wakes the loop when work is enqueued; polling every
  `OPENPHOTOS_WORKER_POLL_SECONDS` (5) is the fallback if the connection drops. The connection is
  its own (not from the pool), with TCP keepalives and a `SELECT 1` probe after 30 s of quiet; it
  reconnects with exponential backoff (1 s doubling to 60 s, with jitter) and re-checks the keys
  and the queue on every reconnect. It needs the database's direct port: a transaction-mode
  PgBouncer (PlanetScale's 6432) cannot carry LISTEN, and the worker and API log a warning for it.
* Health (optional): with `OPENPHOTOS_WORKER_HEALTH_PORT` set the worker serves `GET /healthz` on
  `OPENPHOTOS_WORKER_HEALTH_HOST` (`0.0.0.0`) from the moment it starts: 200 with
  `{"status": "ok", "phase": "running", "loop": "alive", "database": "ok", "keys": ..., "listening": ...}`
  while the job loop went round within `max(60, 6 * poll)` seconds and `SELECT 1` answers (cached
  for 5 s, 3 s timeout); otherwise 503 with the same fields (`phase` `starting`, `waiting`,
  `stopping`; `loop` `stalled`; `database` `unreachable`). `phase` is `stopping` from the first
  SIGTERM on, while running jobs still have their grace period. Setup mode is healthy. Other paths are
  404, other methods 405. Off by default (Compose needs no listener).
* Concurrency: `OPENPHOTOS_WORKER_MAX_CONCURRENCY` (default CPU cores - 1) is how many photos or
  videos are decoded at once, which is what cores and memory limit. Jobs spend most of their time
  waiting for the bucket and the database, so eight times as many (at most 24) are in flight, each
  stage up to its own `concurrency`, holding at most `OPENPHOTOS_DECODE_MAX_ORIGINAL_BYTES` of
  originals in memory together (`openphotos.jobs.limits`). Transcodes leave one decoder free for
  photos when there is more than one. Run several worker processes if you need
  more; they share the queue safely.
* Round trips: with the database in another region each one costs a quarter of a second. One statement
  claims jobs for every stage, a handler reads what it needs in one query and writes in the
  transaction that completes the job, and a pooled connection is tried out only when it was idle for
  10 s. `tests/media/test_pipeline_cost.py` counts them per photo and fails when they grow;
  `tests/media/pipelinekit.py` measures photos per minute against a database and bucket that are far
  away.
* Shutdown: SIGTERM or SIGINT stops claiming and gives running jobs
  `OPENPHOTOS_WORKER_GRACE_SECONDS` (30) to finish. What is left is cancelled and released back to
  `queued` with its attempt refunded; a second signal skips the grace period. On Windows, where
  asyncio has no signal handlers, the worker uses `signal.signal` (Ctrl+C, Ctrl+Break) and the
  selector event loop that psycopg needs.
* Logs: one JSON line per job start and end with `job_id`, `stage`, `asset_id`, `attempt`, `worker`,
  `outcome` and `duration_ms`.

Not here yet: the subprocess sandbox with time and memory limits for decoders (it arrives with the
thumbnail stage), pause for the queue, and the Settings screen.

### Sleeping when idle

For a platform that bills the worker while it runs and can start it on demand. Off by default, and of
no use with Compose; the Cloudflare deployment switches it on
([design](../docs/design/cloudflare-native.md#44-the-worker-sleeps-when-there-is-nothing-to-do)).

| Variable | Default | Meaning |
|---|---|---|
| `OPENPHOTOS_WORKER_SLEEP` | `off` | `on`: the worker agrees to stop when it is idle, and the api marks responses to requests that queued a job. Set it for both. It needs `OPENPHOTOS_WORKER_HEALTH_PORT` |
| `OPENPHOTOS_WORKER_IDLE_MINUTES` | `10` | Minutes after the last job before the worker agrees (1 to 360) |
| `OPENPHOTOS_WORKER_WAKE_MINUTES` | `60` | The recurring stages ask for a sleeping worker at most this often (10 to 1440) |

* The worker never stops by itself. `/healthz` has `sleepInSeconds`: how long until asking is worth it
  (null while a job runs). After recurring stages that found nothing to do that is one minute, not the
  idle time.
* `POST /sleep` on the health port asks. **200** with `wakeInSeconds` (start it again by then for the
  recurring stages), `stages` (jobs of other stages are not its work), `patientStages` and
  `patienceSeconds` (due jobs of these may wait that long): the worker claims nothing more and exits
  with code 0. **409** with a `reason`: a job runs, is due within 5 minutes or belongs to a worker that
  crashed, or a recurring stage was due and has just been queued. **503**: it could not tell. In both
  cases it carries on. Without the setting the path is 404.
* The decision is made under the lock that every claim takes, so a job is either seen by it or left in
  the queue untouched. Whoever queues one later has to start the worker: responses of the api to
  requests that queued a job due now carry `x-openphotos-wake-worker: 1` (`jobs/wake.py`; the proxy in
  front must remove it), and somebody must look at the queue for retries that fall due.
* Until the setup is finished, waiting jobs cannot run, and the worker stays up for them.

### Admin API

Owner only, through `require_role("owner")`:

* `GET /api/admin/jobs/stats`: counts per stage and status, the age in seconds of the oldest due
  queued job per stage and overall, the dead-letter total and the 50 most recent dead jobs with
  their errors. A dead job's `reason` is `keys_not_ready` or `storage_not_configured` when it died
  because setup was not finished (the worker queues those again by itself once the keys are ready),
  else null.
* `POST /api/admin/jobs/{id}/retry`: queue a `dead` or `cancelled` job again (404 unknown, 409 not
  retryable).

## Connecting your bucket

The owner connects the bucket under `/api/admin/storage` (the setup wizard and Settings call it; OP-016).
Every route is owner-only and needs a session younger than `OPENPHOTOS_ELEVATED_SESSION_HOURS`.

| Route | What it does |
|---|---|
| `POST /api/admin/storage/test` | Runs the checks with the settings and credentials in the body. Stores nothing |
| `PUT /api/admin/storage` | Runs the checks again and saves the connection, only if no step failed (422 `storage_check_failed` with the report otherwise) |
| `GET /api/admin/storage` | The current connection and its last report. Credentials are never returned: only `stored`, the kind, and the last four characters of the key id |
| `GET /api/admin/storage/distance` | Milliseconds until the database (`databaseMs`) and the bucket (`bucketMs`) answer this server, and on Cloudflare where its container runs (`location`, `region`, `country`) |
| `POST /api/admin/storage/recheck` | Re-runs the checks on the saved connection with the saved credentials and stores the report |

```json
{"provider": "s3", "bucket": "my-openphotos", "region": "eu-west-1",
 "endpoint": null, "pathStyle": false, "prefix": "",
 "credentials": {"accessKeyId": "AKIA...", "secretAccessKey": "..."}}
```

For GCS send `"provider": "gcs"` and `"credentials": {"serviceAccountJson": "<the key file's text>"}`. Leave
`credentials` out to use the server's own identity (the AWS default chain, or Application Default
Credentials on GCP), or send `"keepCredentials": true` to reuse the saved ones when changing other settings.
If `OPENPHOTOS_STORAGE_PROVIDER` is `s3` or `gcs` the bucket comes from the environment instead: `GET` shows
it with `source: "environment"` and `PUT` answers 409 `storage_managed_by_environment`.

**Provider and bucket are fixed once photos exist.** `PUT` answers 409 `storage_locked` if objects are
stored and the provider, bucket, endpoint or key prefix would change. Credentials, region, path style and
the checksum mode can still change. Moving a library between buckets is not supported yet.

### What the check does

Each step has a status: `ok`, `info`, `warn`, `fail`, `unknown` (the key may not run that check; the message
says what to grant or where to look) or `skipped`. Only `fail` blocks saving. Probe objects live under
`meta/probe/` and are always removed.

| Step | Checks | Not ok means |
|---|---|---|
| `connectivity` | Reaches the bucket and writes a probe object with these credentials | fail |
| `write`, `read`, `range_read` | The object exists, reads back byte for byte, and a range read returns the right slice | fail |
| `list` | Listing finds the probe object | fail |
| `conditional_write` | A create-only write refuses to overwrite | warn (a single server is safe without it) |
| `multipart` | A multipart upload of three parts (5 MiB, 5 MiB, 64 bytes), cut the way uploads are, completes and is cleaned up | fail (warn if unsupported, or if 10 MiB take over 40 seconds) |
| `delete` | Delete removes the object | fail |
| `public_access` | S3: public access block, policy status, ACLs. GCS: IAM `allUsers` and `allAuthenticatedUsers`, public access prevention. Both: an unauthenticated read of the probe object | **fail, blocks saving**; unknown if not inspectable |
| `versioning` | Versioning status | warn when on: deleted data persists and is billed, including face data |
| `lifecycle` | Enabled rules that delete or move objects under your prefix | warn |
| `abort_multipart` | A rule that aborts incomplete multipart uploads (GCS: one that removes `!mpu/`) | warn, with a suggested rule |
| `clock_skew` | Server clock against the provider's `Date` header | warn above 5 minutes |
| `egress` | Region and a note on egress fees | info |

The anonymous read is the check that works on any provider, including ones with no policy API. It is a
plain HTTP GET from this server to the object URL; it is skipped for GCS emulators.

### Recommended bucket settings

* **Block all public access.** S3: all four Block Public Access settings on. GCS: public access prevention
  `enforced`, uniform bucket-level access on. Objects are encrypted, so a public bucket would leak names,
  sizes and timing, not photos, but it is still refused.
* **No versioning**, or understand it: with versioning on, deleted and replaced objects stay and are billed,
  and "delete this person's face data" does not remove old versions. If you need it, add a rule that expires
  noncurrent versions after a few days.
* **A rule that aborts incomplete multipart uploads** after 7 days (below).
* **No lifecycle rule that expires or transitions** `o/`, `d/`, `keys/` or `backups/`.
* Put the bucket in the region where the server runs: reads that leave the provider's network are billed.

S3 abort rule:

```json
{"Rules": [{"ID": "openphotos-abort-incomplete-multipart", "Status": "Enabled",
            "Filter": {"Prefix": ""},
            "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 7}}]}
```

GCS cleanup rule (use `matchesPrefix` `<your prefix>!mpu/` if you set a prefix). Keep its age above the
upload session lifetime (`OPENPHOTOS_UPLOAD_SESSION_TTL_HOURS`, 7 days), or it deletes the parts of uploads that
can still be resumed:

```json
{"rule": [{"action": {"type": "Delete"}, "condition": {"age": 8, "matchesPrefix": ["!mpu/"]}}]}
```

### Minimal permissions

**AWS S3.** The policy under "S3 and S3-compatible storage" is all the server needs to run. The checks use
more, all read-only and all optional: without them the matching step is `unknown`, never a failure.

```json
{"Effect": "Allow",
 "Action": ["s3:GetBucketPublicAccessBlock", "s3:GetBucketPolicyStatus", "s3:GetBucketAcl",
            "s3:GetBucketVersioning", "s3:GetLifecycleConfiguration", "s3:GetBucketLocation"],
 "Resource": "arn:aws:s3:::BUCKET"}
```

The server never needs to create buckets or change a bucket policy; do not grant `s3:*`.

**S3-compatible** (MinIO, R2, B2, Wasabi, SeaweedFS, Garage): a key limited to one bucket with read, write,
delete and list. Many do not implement the bucket-settings APIs, so those steps are `unknown` and the
anonymous read is the public-access check. Set the endpoint URL, `pathStyle` for self-hosted servers, and the
checksum mode if uploads fail (see the checksum note above).

**Google Cloud Storage.** `roles/storage.objectUser` on the bucket (permissions in the table above). Optional,
for the inspection steps: `storage.buckets.get` and `storage.buckets.getIamPolicy`, for example through
`roles/storage.legacyBucketReader` on the bucket.

### How credentials are stored

Entered credentials are sent over HTTPS to the server and sealed with `seal_secret` under `K_secrets`
(derived from the master key) into `storage_config.credentials_enc`. The sealed value is bound to the row:
it is authenticated with the instance id and the name `storage_config.credentials:<row id>`, so copying it to
another row or instance yields nothing. They are unsealed in memory when the store is built. They never appear
in a response, a log line, an audit entry, the stored report or an error message (the tests grep for them;
request validation errors omit the rejected input). Sealing and opening use the master key and instance id
held by the key ring (see "Keys, recovery kit and backups"): before key setup the API answers 409
`setup_incomplete` (connecting with the server's own cloud identity needs no key, so it still works), with a
missing or wrong key it answers the key error's code with 503, and a key that does not open the saved
credentials answers 409 `credentials_unreadable`. Master-key rotation reseals the saved credentials.

At runtime the app's store comes from `StoreProvider` (`storage/runtime.py`): the saved connection if there
is one, otherwise the `OPENPHOTOS_STORAGE_*` settings (`file` in development and tests). It is cached,
reloaded after a save, and compared with the saved connection every 60 seconds so other API processes
follow a change. As long as nothing changed it keeps its open connections.
`storage.save` and `storage.recheck` go to the audit log with the provider, bucket and result counts.

### Limits

* No schedule runs the check daily yet; `POST /recheck` and the stored report are what a job will call.
* The instance marker (`meta/instance.json`) is checked when key envelopes are published (OP-019), not by
  this check, so connecting a bucket that belongs to another instance is caught at key setup.
* `openphotos backup restore` builds its store from the `OPENPHOTOS_STORAGE_*` settings: it starts from an
  empty database, which has no saved connection. The other CLI commands use the saved connection.
* A public bucket cannot be overridden: fix the bucket and check again.
* The anonymous read and the S3 bucket APIs assume the endpoint you enter is yours; the server contacts it.

## Metadata

The `metadata` stage (`jobs/metadata.py`, name in `jobs/stages.py`) reads an original once and
fills in what the library needs to sort, group and map it. The parsers and the date rules live in
`openphotos/media/` and have no database or network dependency.

### What is read, and how much of the file

The original is read through the decrypting store with ranged reads, so a multi-gigabyte video
costs a few kilobytes of bucket traffic.

| Format | Read | Gives |
|---|---|---|
| JPEG, WebP, TIFF-based RAW (DNG, NEF, ARW, CR2, ORF, RW2), Fuji RAF | the first 2 MiB | EXIF, XMP, IPTC, dimensions |
| PNG | chunk headers up to the first `IDAT`, `eXIf` and XMP chunks | EXIF, XMP, dimensions |
| HEIC, AVIF | the `meta` box (items, `iloc`, `ispe`, `irot`), then the Exif item | EXIF, XMP, dimensions, rotation |
| MP4, MOV, 3GP | top-level box headers, then `moov` wherever it is (start or end) | creation time, Apple `creationdate`, location, duration, codec, audio, size and rotation |
| GIF | the header | dimensions |

Stored in `asset_metadata`: the tag dump as JSONB (binary values such as MakerNote dropped,
serial numbers dropped, strings and lists capped, 48 KiB in total; `_truncated` names sections
that were dropped), the parser version, and typed columns for lens, software, exposure time, f
number, ISO, focal length (and 35 mm equivalent), GPS direction and stored dimensions.
On `assets`: capture date (below), GPS latitude, longitude and altitude (`gps_source = 'exif'`),
orientation, dimensions after orientation (only while the thumbnail stage has not set them),
duration, video codec, audio flag and `camera_id`. Cameras are normalized (`NIKON CORPORATION` and
`Nikon` are one camera; a model that repeats the make loses the repeat) and shared per library.
Videos are not transcoded or probed with ffprobe here; OP-028 adds that.

### Capture date

`resolve_capture_date` (`media/dates.py`) is a pure function. The first plausible candidate wins:

1. EXIF `DateTimeOriginal` with `SubSecTimeOriginal` and `OffsetTimeOriginal`: `exif`, or `exif-no-tz`
2. other EXIF dates (`DateTimeDigitized`, `DateTime`): `exif-other`
3. XMP (`exif:DateTimeOriginal`, `xmp:CreateDate`, `photoshop:DateCreated`): `xmp`
4. IPTC `DateCreated` and `TimeCreated`: `iptc`
5. QuickTime: Apple `creationdate` (local time and offset), then the UTC `mvhd`/`tkhd` creation time: `video-meta`
6. GPS date and time (UTC): `gps`
7. a date in the file name: `filename`
8. the modified time the browser reported at upload (job payload `client_modified_at`, ISO 8601): `file-mtime`
9. the upload time: `upload-time`

File name patterns: `IMG_/VID_/PANO_/BURST..._YYYYMMDD_HHMMSS`, `PXL_YYYYMMDD_HHMMSSmmm` (Pixel, UTC),
`Screenshot_YYYY-MM-DD-HH-MM-SS` and macOS `Screenshot ... at HH.MM.SS`, Signal, `IMG-YYYYMMDD-WAnnnn`
(WhatsApp: date only, noon), generic `YYYYMMDD_HHMMSS` or `YYYY-MM-DD HH.MM.SS`, and bare Unix
epoch names. `DSC_0001.jpg` and `IMG_1234.HEIC` have no date.

A candidate is skipped, with the reason kept, when it is an epoch default (1601, 1904, 1970, 1980
or 2000-01-01), before 1900, or more than a day after the upload time. Dates before 1990 are
kept (film scans) with `low` confidence.

`taken_at_local` is the wall-clock time as written and is what the timeline groups by; it is never
converted. The zone comes from `OffsetTime*`; if that is absent but the file has a GPS time, the
offset is the camera clock minus the GPS clock, snapped to 15 minutes (accepted only when within
4 minutes of a 15-minute step and between UTC-12 and UTC+14); otherwise it stays unknown and
`tz_offset_min` and `taken_at_utc` stay null. An instant whose zone is unknown (container UTC, GPS
time, mtime, Pixel file names) sets `taken_at_utc` and puts the UTC wall clock in
`taken_at_local`, with `tz_offset_min` null. `taken_at_confidence` is `high` (camera clock with a
known or inferred zone, Apple `creationdate`), `medium` (zone unknown, XMP, IPTC, container or
GPS time, a file name with a time) or `low` (file name date only, mtime, upload time, pre-1990).

A date edited by the user (`taken_at_source = 'user'`) is never overwritten when the stage reruns;
the rerun only refreshes `assets.taken_at_original`, the extracted value that "Revert to original"
restores ("Correcting dates" below).
There is no bundled time zone database: `timezonefinder` is about 50 MB with numpy. The hook
`openphotos.jobs.metadata.tz_lookup(lat, lon, local) -> offset minutes` is where one would plug in.

### Robustness

Parsers are written for hostile input: every read is bounds-checked, IFD loops and sub-IFD depth
are cut, entry, value and box counts are capped, boxes larger than 32 MiB are ignored, XMP is read
with bounded regular expressions (no XML parser, so no entity expansion; packets with a DOCTYPE
are refused), PNG XMP inflation is capped, and the whole extraction has a 90 second budget (the job
timeout is 120 seconds). Corrupt metadata in a recognized format yields what could be read, and the
problems are listed in the dump under `errors`. A file that is none of the supported formats gets
the fallback date (file name, mtime or upload time), which is committed, and the job then fails
permanently (`PermanentError`) so it is visible in the dead-letter list. A format that is stored but
has no metadata reader (Matroska, AVI, MPEG, MXF, R3D, and CRW, MRW and X3F) gets the same date and the
job succeeds.

### Choices and licences

* No metadata library is used. The EXIF/TIFF, JPEG, PNG, WebP and ISO-BMFF readers are about 1,300
  lines of this project's own code (AGPL-3.0-only): nothing new to ship, no native code, nothing
  to add to the Docker image, and the limits above are enforced in one place.
* ExifTool (Perl, Artistic-1.0 or GPL-1.0+) would cover more formats (maker notes, RAW makers, more
  video containers) but needs Perl in the image and a subprocess per worker; it is not used. If
  more coverage is needed, run it only as a fallback for formats that report `recognized = false`.
* Considered and rejected: `exifread` (BSD-3, but no ranged reads and no QuickTime), Pillow with
  `pillow-heif` (HPND and BSD-3, bundles LGPL libheif, large wheels, decodes pixels we do not
  need), `hachoir` (GPL-2.0+, not compatible with AGPL-3.0-only), `pymediainfo` (native library),
  `timezonefinder` (MIT, but about 50 MB).

### Limits

* MakerNote contents, lens corrections and RAW-specific data are not read.
* PNG `eXIf` after the first `IDAT` is not read; HEIC uses the first image properties (`irot` yes,
  `imir` no); Canon CR3 and other RAW containers beyond the TIFF-based ones are recognized but yield
  no metadata yet.
* Without GPS or `OffsetTime`, the zone of a camera photo is unknown, and a video's container date
  is shown as UTC.
* `client_modified_at` comes from the client's `lastModified` at upload create (OP-023).
* The `place` stage (OP-025's reverse geocoding bullet) is not part of this change.

## Thumbnails and previews

The `thumb` stage (OP-026) turns a photo into what the grid and the viewer show. It runs after
upload, in the worker, and writes everything encrypted.

| Output | Where | What |
|---|---|---|
| `thumb_s` | same | WebP, quality 75, **short** edge 200 px, long edge at most 600 px, never enlarged: 1x screens and dense views |
| `thumb_m` | same | WebP, quality 70, short edge 400 px, long edge at most 1200 px, never enlarged: 2x screens |
| `thumb256` | `stored_objects` (role), bucket `d/<2 hex>/<id>` | WebP, quality 80, longest edge 256 px, aspect kept, never enlarged. Kept for clients that predate the sized set; a 3:2 landscape gets 171 px of height, soft on a 2x row of 180 to 240 px |
| `preview2048` | same | WebP, quality 80, longest edge 2048 px (2x for a 1024 px viewer), never enlarged |
| `assets.width`, `height` | row | size of the original after EXIF orientation |
| `assets.thumbhash` | row | ThumbHash placeholder, about 25 bytes (the client decodes it to a blurred image) |
| `assets.phash` | row | 64-bit dHash of the oriented thumbnail, signed bigint with the same bits; near-duplicates are a small Hamming distance (`openphotos.media.derive.hamming`) |
| `assets.dominant_color` | row | mean sRGB colour, 3 bytes |
| `assets.preview_status`, `preview_error` | row | `ready`, `failed` or `unsupported`, and the reason |

While more photos wait for the decoder than it takes at once, `thumb` makes only the thumbnails and
queues the `preview` stage, which adds `preview2048` once no thumbnail is waiting. A large upload
therefore fills the grid first; the viewer shows `thumb_m` until the preview is there.

Derivatives hold no metadata: no EXIF, GPS, XMP or ICC profile (colours are converted to sRGB
first). Every derivative is its own encrypted object (a fresh data key under the library key,
role in the header), so a thumbnail is as protected as the photo. `thumbhash`, `phash` and
`dominant_color` are low-resolution values derived from content and sit in Postgres (encryption
design section 4.2).

Formats: JPEG, PNG, WebP, GIF (first frame), TIFF (first page), HEIC/HEIF (primary image) and AVIF.
EXIF orientation 1 to 8 is applied. RAW files are described under [RAW](#raw), originals of
many megapixels or hundreds of megabytes under [Heavy files](#heavy-files). `assets.preview_source`
says which pixels the derivatives came from (`image`, `embedded` or `demosaic`).
Videos are the `video` stage's: see [Video](#video).

### Thumbnail sizes

The grid shows justified rows 180 to 240 CSS px tall, so a tile is sized by its **height** (its
short edge, for a landscape picture), not by its longest edge. `thumb_s` and `thumb_m` follow that:

| Variant | Short edge | Long edge cap | WebP quality | 3:2 landscape | Portrait 2:3 | Square | 3:1 panorama |
|---|---|---|---|---|---|---|---|
| `thumb_s` | 200 | 600 (3x) | 75 | 300 x 200 | 200 x 300 | 200 x 200 | 600 x 200 |
| `thumb_m` | 400 | 1200 (3x) | 70 | 600 x 400 | 400 x 600 | 400 x 400 | 1200 x 400 |
| `thumb256` (legacy) | | 256 | 80 | 256 x 171 | 171 x 256 | 256 x 256 | 256 x 85 |

The size rule is `openphotos.media.sizes.thumb_dimensions`: scale so the short edge is the
target, but not more than the long-edge cap allows, and never above 1 (a picture smaller than the
target keeps its own size). When no preview is wanted the decoder shrinks the source only as far as
the largest of these needs (600 px for a 3:2 photo, 1200 for a panorama), so a 24 MP JPEG costs a
1/8 shrink-on-load instead of 1/16.

**Byte budgets.** Quality was tuned per size by encoding generated photo-like pictures (1/f noise,
hard edges and sensor grain, 3000 x 2000 and similar) at q60 to q80 and picking the knee: below it
the files stop shrinking much, above it they grow fast. libwebp effort 6 (about 10 % smaller than
the default; 40 to 520 ms per thumbnail, once per photo) is used for both.

| Picture | `thumb_s` (q75) | `thumb_m` (q70) |
|---|---|---|
| 3:2 landscape | 10.5 KB | 34 KB |
| 2:3 portrait | 9.8 KB | 31 KB |
| square | 6.3 KB | 19 KB |
| 3:1 panorama | 20 KB | 66 KB |

That is the busy end: sensor grain and fine texture everywhere, which compresses worst. The test
fixtures (`tests/media/test_thumb_sizes.py`) measure 6 to 8 KB and 17 to 23 KB for 3:2, 2:3 and
square, and a smooth sky or a studio background is smaller still. Expect 8 to 15 KB and 20 to
40 KB for typical photos. A panorama has three times the pixels of a 3:2 picture at the same short
edge, so its files are about twice as big.

**Why not AVIF.** AVIF thumbnails were measured and rejected. At the same PSNR as the WebP files
AVIF (libaom) was 1 % smaller at short edge 200 and 7.5 % smaller at 400 (3 to 10 %), well short of
the 20 % that would justify a second format, and it encoded 5 to 10 times slower. The production
image has no AV1 encoder either (only decoders are installed, see `docs/design/codecs.md`, which
has the details).

**Existing libraries.** `DERIVE_VERSION` is now `3:...`, so `rerun_stale(db, stage="thumb")`
re-queues every photo made under version 2 at `PRIORITY_BACKFILL` (90, behind uploads, which are
10), a few at a time (the stage runs two jobs per worker). Until a photo has been regenerated it
has no `thumb_s` or `thumb_m` and the client uses `thumb`. A RAW is regenerated from its embedded
JPEG by ranged reads, so the backfill reads a few MB per RAW, not the file. Videos are not touched
by this backfill (re-running the `video` stage would transcode them again): a video gets its sized
thumbnails the next time its video stage runs, and new videos get them at upload.

**Using them (client).** `GET /api/assets/{id}` lists what exists in `thumbs`, narrowest first,
each with `variant`, pixel `width` and `height`, `version` and a ready `url` (`?v=` makes it
immutable). List rows carry the same names and versions in `variants`;
`openphotos.media.sizes.thumb_entries(width, height, versions)` computes `thumbs` from the asset's
size and those versions, if a client or another endpoint wants the pixel sizes without the detail.
Build the tile like this:

```html
<img
  src="/api/assets/ID/thumb_s?v=VS"
  srcset="/api/assets/ID/thumb_s?v=VS 300w,
          /api/assets/ID/thumb_m?v=VM 600w"
  sizes="300px"
  width="300" height="200"
  loading="lazy" decoding="async" alt="">
```

* `srcset` with `w` descriptors and an accurate `sizes` (the width the tile is laid out at, which in
  a justified row is `row height x aspect ratio`, so set it per tile) lets the browser pick
  `thumb_s` on a 1x screen and `thumb_m` on a 2x one, and `thumb_m` again when the grid is zoomed
  in. Set `width` and `height` from the asset's size so the row does not reflow. The `w` values are
  the file widths from `thumbs` (exact for photos, within a pixel for videos and for RAW files
  with a small embedded preview).
* Show the ThumbHash as the background and fade the image in. In the dense, zoomed-out views
  (tiles of about 100 to 150 px) `sizes` makes the browser pick `thumb_s` even on 2x screens.
* A library that has not been regenerated yet lists only `thumb`: use `src=".../thumb?v=..."` with
  no `srcset`.
* Always include `?v=`: that is what makes the response `private, max-age=31536000, immutable`
  (the browser never revalidates, and a regenerated file has a new URL). Without it the answer
  revalidates by ETag.

### Failures

A file that cannot be decoded sets `preview_status = failed` with `preview_error` one of `corrupt`,
`unsupported` (not an accepted format, or a HEIC/AVIF codec missing), `pixel_limit`, `too_large`,
`timeout`, `memory` or `crashed`, and the job fails permanently (it is listed with the dead jobs;
`retry_dead` re-runs it after a limit is raised). The UI shows "couldn't make a preview" from the
status. A rerun that fails keeps the derivatives it already has. A missing libvips is not a file
problem: the job retries and the status is not touched.

### The decoder sandbox

Decoders parse hostile input, so the server process never does. Each image is decoded by a child
process (`python -I -m openphotos.media._decode_child`, started by `openphotos.media.sandbox`):

* **Deadline**: `OPENPHOTOS_DECODE_TIMEOUT_SECONDS` (60) plus `OPENPHOTOS_DECODE_SECONDS_PER_MB`
  (0.5) per MiB of original; the child is killed, not asked.
* **Memory**: `OPENPHOTOS_DECODE_MEMORY_MB` (4096) as an address-space limit (`RLIMIT_AS`), plus the
  file's size when the child maps a scratch file, plus a CPU limit; Linux only. On Windows (development) there is no memory limit, only the deadline.
* **No network**: the child leaves the network namespace when the kernel allows it, and an audit
  hook refuses sockets, new processes, `exec` and `fork` in its Python code on every platform.
  Docker's default seccomp profile blocks the namespace call, so in a container this is the hook
  only: also restrict the worker container's network. See `docs/design/codecs.md` section 5.
* **Clean environment**: no database URL, keys or proxy variables are passed; the working
  directory is an empty temporary directory.
* **Input**: up to `OPENPHOTOS_DECODE_MAX_ORIGINAL_BYTES` (256 MiB) the decrypted original is passed
  over a pipe from memory, so no unencrypted file is written. Larger originals (up to
  `OPENPHOTOS_DECODE_MAX_SCRATCH_BYTES`, 4 GiB) are streamed into the scratch directory and the
  child opens the path: see [Heavy files](#heavy-files). Over that, `too_large`.
* **Decompression bombs**: the header is read first; images over `OPENPHOTOS_DECODE_MAX_PIXELS`
  (500 million) are refused with `pixel_limit` before any pixel is decoded.
* **Allow-list**: the format is taken from the magic bytes and only the formats above are decoded;
  libvips is run with `VIPS_BLOCK_UNTRUSTED=1`.

A child costs a fraction of a second of start-up on Linux (1 to 2 s on Windows), which is why the
stage runs two at a time per worker by default; measuring the 8 photos/s target on the reference
server belongs to the performance job (OP-033), and a warm child pool is the follow-up if it is
short.

### Settings

* `OPENPHOTOS_CIPHERTEXT_CACHE_DIR`, `OPENPHOTOS_CIPHERTEXT_CACHE_BYTES` and
  `OPENPHOTOS_CIPHERTEXT_CACHE_MAX_OBJECT_BYTES`: the API's ciphertext cache for these files, see
  [Ciphertext cache](#ciphertext-cache) under Media delivery.
* `OPENPHOTOS_PREVIEWS`: `eager` (default) makes both sizes at upload; `lazy` makes only the
  thumbnail. In lazy mode a `thumb` job with payload `{"preview": true}` makes the preview (the
  media endpoint, OP-029, enqueues it when a viewer asks).
* `OPENPHOTOS_DECODE_TIMEOUT_SECONDS`, `OPENPHOTOS_DECODE_SECONDS_PER_MB`,
  `OPENPHOTOS_DECODE_MEMORY_MB`, `OPENPHOTOS_DECODE_MAX_PIXELS`,
  `OPENPHOTOS_DECODE_MAX_ORIGINAL_BYTES` and `OPENPHOTOS_DECODE_MAX_SCRATCH_BYTES`, as above and
  under [Heavy files](#heavy-files).

### Rerunning and versions

A rerun writes the new objects, switches the database to them in one commit, then deletes the old
objects from the bucket, so a crash leaves the old set, or the new set plus at worst one
unreferenced object (the purge job, OP-031, is the place to sweep those). The handler version is
`openphotos.media.derive.DERIVE_VERSION` (sizes, quality, hash version). Change a size and call
`openphotos.jobs.rerun_stale(db, stage="thumb")` to re-queue every asset made under the old one.

### Libraries and licences

libvips (LGPL-2.1+) with libheif and libde265 (LGPL-3.0), dav1d and libaom (BSD-2-Clause) is used
as a system library; nothing is statically linked. HEIC is HEVC: see the patent note and the full
component list in `docs/design/codecs.md`. The image installs the libvips and libheif decoders
from Debian; the HEVC encoder (x265, GPL) is not installed. For development on Linux, install
libvips with libheif from the system (`apt install libvips42t64 libheif-plugin-libde265
libheif-plugin-dav1d`); on Windows `uv sync` installs the `pyvips-binary` wheel (AVIF works, the
HEIC tests skip locally and are required in CI with `OPENPHOTOS_REQUIRE_HEIC=1`).

### Not here yet

The 8 photos/s measurement (OP-033), and a seccomp filter for the child.

## RAW

RAW files (OP-027) are photos with `is_raw` set. The original is stored and downloaded untouched
(byte for byte what was uploaded); the previews are WebP like every other photo's.

### Where the pixels come from

1. **The camera's own JPEG** (`assets.preview_source = embedded`) when the file carries one with a
   long edge of at least 1600 px. Most RAW formats do: NEF, CR2, ARW, DNG, ORF, RW2, PEF in the
   TIFF structure (IFD0, IFD chain, SubIFDs, Panasonic's `JpgFromRaw`), RAF in its fixed header,
   CR3 in the `PRVW` box and the JPEG track in `mdat`. `openphotos.media.rawscan` finds the
   largest one with a few ranged reads (see [Heavy files](#heavy-files)), without decoding.
2. **LibRaw** (`demosaic`) when there is no embedded JPEG of 1600 px or more: camera white balance,
   AHD demosaicing, sRGB, 8 bits. Files of 4096 px or more on the long edge are developed at half
   size (each 2x2 sensor block becomes one pixel), which still gives a 2048 px preview and costs
   a quarter of the memory and time. For makers `rawscan` does not know (CRW, MRW, X3F, previews
   hidden in a MakerNote) LibRaw's own thumbnail extractor is asked first.
3. **A smaller embedded JPEG** (`embedded`) when LibRaw cannot develop the file (a camera newer
   than the LibRaw in the image): a 640 px picture is better than a placeholder.
4. Otherwise the file is **undecodable**: it is stored, `preview_status = unsupported` with
   `preview_error = raw_undecodable`, the job succeeds (retrying cannot help until LibRaw is
   updated; `rerun_stale(stage="thumb")` after an upgrade), and the client shows a placeholder
   with the reason. A damaged RAW (truncated, corrupt) fails like any file: `preview_status =
   failed`, a permanent job error.

Orientation comes from the RAW. The embedded JPEG may carry its own orientation tag, none, or
pixels the camera already rotated; `rawscan.choose_orientation` compares the JPEG's shape with the
sensor's shape and the RAW's tag and picks the one that makes the picture the shape the RAW says
it is. LibRaw rotates its own output from the RAW's flip (it supports 0, 180 and 90 degrees; the
mirrored values 2, 4, 5 and 7 are not in RAW files in practice). `assets.width` and `height` are
the RAW's size when the picture has the RAW's shape (so a 61 MP file reports 61 MP although
the preview is 1620 px), the picture's own otherwise (a square crop mode).

### Metadata

TIFF-based RAW files report the sensor size from the largest SubIFD (IFD0 is a thumbnail in NEF
and ARW, a preview in DNG), camera, lens (`LensModel`), exposure, ISO, focal length and capture
time from EXIF; CR3 from its CMT boxes (EXIF IFD0, Exif and GPS IFDs); RAF from its embedded JPEG.
MakerNotes are not parsed, so a lens that only the maker's note names (older Nikon and Canon
bodies) is missing.

### RAW+JPEG pairs

A RAW and a JPEG (or HEIF) of the same library with the same file name stem (case-insensitive),
capture times at most 2 seconds apart (both from a real EXIF, XMP, IPTC or GPS stamp), neither
trashed, are linked in `assets.paired_with` (both rows point at each other) at the end of the
`metadata` stage (`openphotos.media.pairing`). The JPEG is the display item: the client shows its
tile and hides a RAW that has a `paired_with`, offering the RAW as "download original (RAW)" of
the same item. Both stay independent assets with their own original, derivatives and download.
Ambiguity (two JPEGs for one RAW), an already paired file, two RAWs and other libraries never
pair. `GET /api/assets/{id}` returns `paired_with` and `preview_source`.

### Decoder, licences and limits

LibRaw through [`rawpy`](https://github.com/letmaik/rawpy) (MIT) in the sandboxed decoder child;
LibRaw is LGPL-2.1 or CDDL-1.0 and ships in the rawpy wheel as a shared library built without the
GPL demosaic packs. Why rawpy, and the alternatives, in `docs/design/codecs.md` section 7. Limits:
no RawSpeed, no lens correction, no vendor colour profiles (the camera's JPEG has them, the
development does not), AHD only, 8-bit output, a camera newer than the LibRaw in the image
is `raw_undecodable` until the image is updated, and CR3 files from cameras that use the C-RAW
codec are developed only when LibRaw supports the model.

## Heavy files

The owner's library has 60 to 100 MP bodies (45 to 120 MB RAW), medium format (100 to 400 MB),
pixel-shift composites (180 to 400 MP) and 16-bit TIFF exports of 300 MB to 2 GB. Three rules keep
all of them cheap or bounded, for every image type:

* **A RAW preview costs a few megabytes of I/O however big the file is.** The `thumb` job does not
  decrypt a RAW. It reads the IFDs or boxes through `EncryptedStore.get_range` (only the 64 KiB
  chunks that cover each range are fetched and decrypted), picks the largest embedded JPEG,
  reads just that range and sends it to the decoder child (`mode=embedded`). The structure
  parser (`rawscan`, pure Python, memory safe, bounded: IFDs, entries, boxes, segments, bytes)
  runs in the worker process; every byte that reaches a native decoder (the JPEG) is decoded in
  the sandbox. The log line `raw preview by ranged reads` records `scan_bytes`, `preview_bytes`
  and `original_bytes`.
* **Above `OPENPHOTOS_DECODE_MAX_ORIGINAL_BYTES` (256 MiB) the original is streamed to scratch.**
  When a full decode is needed (any image over the cap, or a RAW without a usable preview), the
  decrypted original is streamed into `OPENPHOTOS_SCRATCH_DIR` with the same rules as video
  (`jobs/scratch.py`: a 0700 directory per job, a 0600 fixed-name file, a free-space check, removed
  in a `finally`, stale directories swept after two days). The child gets the path and opens it
  with libvips sequential access; `RLIMIT_AS` is `OPENPHOTOS_DECODE_MEMORY_MB` plus the file's
  size (libvips maps the file). Up to `OPENPHOTOS_DECODE_MAX_SCRATCH_BYTES` (4 GiB); above that
  `too_large`. **Operator duty, the same as for video:** mount a tmpfs at the scratch directory
  (size it for the largest original you accept) or point it at the encrypted volume; with disk
  encryption off, a decrypted original can survive on disk after a crash until the next sweep.
* **Pixels are bounded by shrink-on-load and a declared-size check.** The header's declared size is
  compared with `OPENPHOTOS_DECODE_MAX_PIXELS` (500 million, so 400 MP pixel-shift files fit)
  before anything is decoded. JPEGs are decoded with DCT scaling (one eighth of the pixels at most
  at the preview size), TIFF and PNG sequentially through `vips_thumbnail`, so memory does not grow with
  the pixel count. LibRaw development of a RAW over 4096 px is done at half size.
* **The deadline scales with the file**: `OPENPHOTOS_DECODE_TIMEOUT_SECONDS` (60) plus
  `OPENPHOTOS_DECODE_SECONDS_PER_MB` (0.5) per MiB; the `thumb` job's own timeout is 30 minutes.

Measured on the development machine (Windows, 12-core x86-64, libvips 8.18 from `pyvips-binary`,
decoder child included, one image at a time; Linux timings are in the PR): see the pull request
for OP-027.

## Deep zoom

Photos whose long edge is over `OPENPHOTOS_TILES_MIN_LONG_EDGE` (4096 px) get a tile pyramid
(OP-039) so the viewer can zoom to full resolution without the original. The format decision and
measurements are in `docs/design/codecs.md` section 10; storage overhead for operators in
`docs/self-hosting.md` section 15.

### Format

Deep Zoom (DZI) geometry, as libvips `dzsave` writes it: 512 px tiles, 1 px overlap on inner
edges, WebP q82. Level `L` of a `W x H` picture is `ceil(W / 2^(max - L)) x ceil(H / 2^(max -
L))` with `max = ceil(log2(max(W, H)))`; the levels stored are from the first that fits in one
tile (`minLevel`) up to full size (`maxLevel`). Tile `(x, y)` of a level covers
`[x*512 - (x > 0), min((x+1)*512 + 1, width))` horizontally, likewise vertically.
`media/pyramid.py` is the reference implementation; it is checked against `dzsave` in the tests.

### Storage: one encrypted pack per photo

All tiles of a photo are **one object**, the pack: the tiles concatenated in canonical order
(smallest level first, then rows top to bottom, then columns left to right), encrypted as one
OPHE object (role `tiles`, `0x09`; key `d/<2 hex>/<object id>`, like the other derivatives). Its
index is in the database, `asset_tiles` (one row per photo: geometry, format, source, version,
and `offsets`, `count + 1` big-endian u32 byte offsets into the plaintext).

Why not one object per tile: a 50 MP photo has 282 tiles and a 100 MP one 566. As objects that
is 282 PUTs (a cost on S3 and R2, where writes are the expensive class), 282 `stored_objects` rows
(every row runs the change-feed triggers, and access checks load an asset's objects), and a bucket
listing that grows by an order of magnitude. The pack is one PUT (streamed, multipart when
large), one row, and a tile is **one ranged GET** of the 64 KiB chunks that cover it (a tile is
about 55 KB, so usually one or two chunks): OPHE's chunking gives random access without
splitting the object. Re-tiling writes a new pack and swaps rows in one transaction; the old pack
is deleted after the commit (a crash leaves an orphan for the sweep, never a broken pyramid).

### Endpoints

Same access rules as the other variants: the owner, or a recipient of a shared album containing
the photo (`media.access.readable_asset`). A trashed photo is readable by its owner only (the
trash view), and not at all once a purge is requested; photos without a pyramid are 404, with
the same body as a missing asset. The asset row and `GET /api/assets/{id}` list `variants.tiles` (its `version`) once the
pyramid exists.

* `GET /api/assets/{id}/tiles/manifest?v=<version>`:

  ```json
  {
    "width": 6000, "height": 4000, "tileSize": 512, "overlap": 1,
    "format": "webp", "mime": "image/webp",
    "minLevel": 9, "maxLevel": 13,
    "levels": [{"level": 9, "width": 375, "height": 250, "columns": 1, "rows": 1}, "..."],
    "tileCount": 129, "version": "<version>", "source": "image",
    "tileUrl": "/api/assets/<id>/tiles/{level}/{x}_{y}?v=<version>"
  }
  ```

  `source` is `image`, `embedded` (a RAW's full-size camera JPEG) or `demosaic` (developed by
  LibRaw). `width`/`height` are the tiled picture's (upright, after EXIF orientation).
* `GET|HEAD /api/assets/{id}/tiles/{level}/{x}_{y}` (also `{x}_{y}.webp`): one tile,
  `image/webp`, with the media security headers. A tile outside the pyramid is 404.

Caching comes from the API itself: with `?v=` equal to the current version, the manifest and
tiles are `private, max-age=31536000, immutable`; otherwise `private, no-cache`.
Strong ETags (per pack, and per tile) answer `If-None-Match` with 304.

The ciphertext cache keeps tiles as the **window of chunks** each was read from (key
`<pack key>#<first byte>-<last byte>`, still ciphertext, at most 512 KiB), never the whole pack. It
is an optional speed-up: without it each tile is one ranged GET. A window that fails
verification is dropped and read again from the bucket once.

### The worker

`thumb` queues `tiles` (priority 35) when it finishes a photo over the threshold. The `tiles`
stage sends the original to the decoder child (in memory up to
`OPENPHOTOS_DECODE_MAX_ORIGINAL_BYTES`, else decrypted to a per-job scratch file that is removed
when the job ends; for a RAW with a full-size embedded JPEG, only that JPEG, by ranged reads). The
child streams the tiles back after a JSON header; the worker checks the header against the
geometry it computes, and encrypts the tiles into the pack as they arrive. Limits: the decoder's
address space (`OPENPHOTOS_DECODE_MEMORY_MB` plus a mapped scratch file), a deadline of
`OPENPHOTOS_TILES_TIMEOUT_SECONDS` (120) plus `OPENPHOTOS_TILES_SECONDS_PER_MP` (2) per
megapixel, at most `OPENPHOTOS_TILES_MAX_TILES` (4096) tiles (a bigger picture is tiled at half
size, or less, until it fits), at most 4 MiB a tile. Pictures that are rotated by EXIF (5 to 8,
3 and 4) are held in memory once at 8 bits per channel, halved until they fit the budget.

A picture the decoder cannot read dead-letters the job (`PermanentError`); the photo just has no
pyramid. A RAW with nothing large enough to tile succeeds without one.

`tiles-backfill` (periodic, every `OPENPHOTOS_TILES_BACKFILL_INTERVAL_MINUTES`, 10; 0 = off)
keeps up to `OPENPHOTOS_TILES_BACKFILL_BATCH` (100) `tiles` jobs queued per library, at backfill
priority (90), newest photos first, for photos that have no `tiles` job at the current version.
A dead job is not retried by the backfill; bumping `TILES_VERSION` re-tiles everything, a batch
at a time.

Purge and trash-empty delete the pack with the photo's other objects (its `asset_tiles` row goes
by `ON DELETE CASCADE`) and evict its tile windows from the ciphertext cache. The orphan sweep
covers packs (they are under `d/`).

### Settings

| Setting | Default | Meaning |
|---|---|---|
| `OPENPHOTOS_TILES` | `on` | `off`: make no new pyramids (existing ones are still served) |
| `OPENPHOTOS_TILES_MIN_LONG_EDGE` | 4096 | photos with a longer long edge get a pyramid |
| `OPENPHOTOS_TILES_MAX_TILES` | 4096 | tiles per photo, at most |
| `OPENPHOTOS_TILES_TIMEOUT_SECONDS` | 120 | decoder deadline, plus the next line |
| `OPENPHOTOS_TILES_SECONDS_PER_MP` | 2 | per megapixel of the photo |
| `OPENPHOTOS_TILES_BACKFILL_BATCH` | 100 | queued `tiles` jobs per library the backfill keeps |
| `OPENPHOTOS_TILES_BACKFILL_INTERVAL_MINUTES` | 10 | how often the backfill runs; 0 = never |

### For the client viewer (OP-039 web)

Fetch the manifest from `variants.tiles`, then build tile URLs from `tileUrl` (they carry `?v=`,
so the browser caches them for good). The geometry is OpenSeadragon's `DziTileSource` with
`tileSize`, `overlap` and the level numbers as given (levels below `minLevel` do not exist; use
the 2048 px preview, `variants.preview`, as the placeholder below them). Requests are
same-origin and cookie-authenticated: use `fetch`/`<img>` with credentials, not a CDN.

## Video

The `video` stage (OP-028, `jobs/video.py`) turns an uploaded video into what the grid and the
viewer need: facts, a poster frame, thumbnails and, when the original would not play everywhere,
an H.264 proxy. It runs after upload at `PRIORITY_VIDEO` (behind new photos; it makes the video's thumbnail too) and one at a time
per worker (`concurrency=1`, lease 2 hours).

| Output | Where | What |
|---|---|---|
| `assets.width`, `height` | row | size **after rotation** (a phone video shot upright is 1080 x 1920) |
| `assets.duration_ms`, `video_codec`, `has_audio` | row | from `ffprobe` |
| `asset_videos` (migration 0011) | row | container, H.264 profile, pixel format, audio codec, frame rate and whether it varies, bitrate, rotation, HDR flag, `proxy_status`, `proxy_reason` |
| `thumb256`, `preview2048` | `stored_objects` | WebP from the poster frame, as for photos (`preview2048` only with `OPENPHOTOS_PREVIEWS=eager`) |
| `poster` | `stored_objects` | the poster frame as WebP, 2048 px at most, always made |
| `assets.thumbhash`, `phash`, `dominant_color`, `preview_status` | row | from the poster frame, as for photos |
| `video720` | `stored_objects` | the proxy, an encrypted MP4 (when `proxy_status` is `ready`) |

**Poster.** One frame at 10 % of the duration (the first seconds are often black), chosen as the
most representative of the next 24 frames (`thumbnail` filter), turned upright by ffmpeg, tone
mapped to SDR if the video is HDR (PQ or HLG, through `zscale` and `tonemap`; if a build has no
`zscale` the plain conversion is used), at most 2048 px. It goes through the same sandboxed decoder
as a photo, so the derivatives and hashes are made by one code path. If 10 % gives no frame, the
first frame is tried.

**Proxy.** H.264 High profile, `yuv420p`, AAC-LC stereo 128 kbit/s, short edge
`OPENPHOTOS_VIDEO_PROXY_HEIGHT` (720, never enlarged: 1280 x 720 or 720 x 1280), CRF
`OPENPHOTOS_VIDEO_PROXY_CRF` (23) with a peak-bitrate cap (4000 kbit/s up to 720, 8000 above),
preset `veryfast`, `+faststart`, rotation applied to the picture (the proxy has no rotation flag),
and **no metadata of any kind**: no GPS, make, model, title or chapters (`-map_metadata -1`,
bit-exact flags). Only the first video and the first audio stream are kept. After encoding, the
proxy is probed again and must be H.264 and about as long as the source. Variable frame rate is
kept as it is. An HDR video is tone mapped to BT.709.

`asset_videos.proxy_status` and what `GET /api/assets/{id}/video` serves for it:

| `proxy_status` | `proxy_reason` | `video` serves |
|---|---|---|
| `ready` | | the proxy (`video720`) |
| `direct` | `browser_playable` | the **original**: an MP4 (not QuickTime) of 8-bit H.264 (baseline, main or high) with AAC or no audio, not HDR, 1920 px or less on the long edge, index first (`moov` before `mdat`), at most `OPENPHOTOS_VIDEO_DIRECT_MAX_BYTES` (1 GiB) and `OPENPHOTOS_VIDEO_DIRECT_MAX_KBPS` (8000) |
| `off` | `disabled` | the original (`OPENPHOTOS_VIDEO_PROXY=off`; the poster and facts are still made). Not every browser plays an HEVC or MOV original: that is the operator's choice. |
| `skipped` | `duration` or `size` | the original: longer than `OPENPHOTOS_VIDEO_MAX_DURATION_SECONDS` (4 h; the poster is still made), or too large: over `OPENPHOTOS_VIDEO_MAX_ORIGINAL_BYTES` (16 GiB) or than the scratch directory can hold (then nothing is read, `preview_status` is `unsupported` with `too_large`, and the job succeeds). One that fits the scratch directory only without a proxy gets its poster |
| `skipped` | `format` | the original, which no browser plays: nothing here has a decoder for it. `preview_status` is `unsupported` with `format`, the app says that there is no preview and offers the download, and the job succeeds. Cinema RAW (BRAW, R3D, CRM, NEV: `NO_DECODER` in `uploads/media.py`), of which only the first 4 KiB are read, and any other video whose codec ffmpeg cannot decode (ProRes RAW in a MOV) |
| `pending` | | nothing yet, or the previous proxy while a rerun makes a new one |
| `failed` | `timeout`, `memory`, `crashed`, `corrupt`, `failed` | 404: no proxy could be made; the client offers the original as a download |

The decision is in `media/ffmpeg.py` (`plan_proxy`), the delivery fallback in
`media/access.py` (`video_is_original`) and `api/assets.py`. A proxy that exists always wins over
the original.

### Failures

A video that cannot be read sets `preview_status = failed` with `preview_error` one of `corrupt`
(no moov, truncated, no video stream, implausible size), `unsupported` (not MP4/MOV/3GP, Matroska/
WebM, AVI, MPEG-TS, MPEG-PS or MXF by its first bytes), `too_large`, `timeout`, `memory` or `crashed`, and the
job fails permanently (dead-letter list; `retry_dead` after a limit is raised). A proxy that fails
after the poster succeeded keeps `preview_status = ready` and sets `proxy_status = failed`; the job
then also fails permanently so it is visible. A missing `ffmpeg`, a full scratch directory or a
lost database connection are not the file's fault: the job retries with backoff and nothing is
marked. Rerunning replaces the objects as the thumbnail stage does (new objects first, one commit,
then the old ones are deleted).

### The ffmpeg sandbox

ffmpeg and ffprobe parse hostile files with a large C code base, so they run like the image
decoder: in a child process, never in the server (`media/ffmpeg.py`, `media/_tool_child.py`).

* **No shell, clean environment, no stdin** (or a pipe that brings the video, for clips): an argument list; only `PATH`, `LANG` and the like
  are passed, no database URL, keys or proxy variables; the working directory is the job's scratch
  directory and `TMPDIR` points there.
* **Limits** (Linux, macOS): `RLIMIT_AS` (`OPENPHOTOS_VIDEO_MEMORY_MB`, 4096), `RLIMIT_CPU`,
  `RLIMIT_FSIZE` (no output larger than about twice what the bitrate cap allows), no core dumps,
  `no_new_privs`, and a new empty network namespace when the kernel allows it (as for the image
  decoder; Docker's default seccomp profile blocks it).
* **Deadlines**: 60 s for `ffprobe`, 120 s for a poster, and `120 s + 3 x duration` for a proxy
  (`OPENPHOTOS_VIDEO_TRANSCODE_TIMEOUT_FACTOR`); at the deadline the whole process group is killed.
* **No URLs, no playlists**: every command carries `-protocol_whitelist file,pipe`, so ffmpeg cannot
  open an `http:` or `tcp:` input even if a file asks it to. Before ffmpeg starts, the first bytes
  of the file must identify one of four containers (MP4/MOV/3GP, Matroska/WebM, AVI, MPEG-TS), or
  MPEG-PS in a file named `.mpg`/`.mpeg` and MXF in one named `.mxf`, and that demuxer is forced with
  `-f`. HLS and DASH manifests, `concat` and `subfile` scripts, SDP
  files and everything else are refused with `unsupported` without ffmpeg ever seeing them. The
  input has the fixed name `input` and is opened as `file:input`.
* **Output**: `ffprobe`'s JSON is capped at 4 MiB and parsed defensively (wrong types, missing
  fields, NaN, absurd sizes are all handled); stderr is capped at 16 KiB.

### Where the decrypted video lives

A video cannot stay in memory: ffmpeg must seek in its input (an iPhone file has the index at the
end) and write a seekable output (`+faststart` rewrites the file), and an hour of 1080p is gigabytes.
So the stage writes the decrypted original and the proxy under `OPENPHOTOS_SCRATCH_DIR` (default:
`openphotos-scratch` in the system temp directory), and this is the one place where this server
writes decrypted user content to a file system. The rules, in `jobs/scratch.py`:

* one directory per job (mode 0700, files 0600), a fixed file name, so nothing user-supplied
  reaches the file system;
* the free space is checked before anything is written (`original + min(original, 4 GiB) + 64 MiB`).
  Jobs that run at the same time count with all the space they asked for, and 1 GiB (or a
  sixteenth of a smaller disk) always stays free, so a video cannot fill the disk under the other
  jobs. A job that has to wait for the space of others is put back for a minute, without
  counting the attempt; a video that would never fit is not tried (see `skipped` above). A video
  takes its decoder slot before it claims space, so a waiting video keeps nothing from the photos;
* the directory is removed in a `finally`: after success, failure, timeout, cancellation and
  shutdown. If the whole worker is killed, the next video job removes `job-*` directories older
  than two days;
* the job log says whether the directory is a `tmpfs` or a `disk`.

**Operator duty.** The production `compose.yml` mounts a size-limited tmpfs for the worker at
`/run/openphotos/scratch` and sets `OPENPHOTOS_SCRATCH_DIR` to it (`OPENPHOTOS_SCRATCH_SIZE`, see
docs/self-hosting.md, "Video scratch space"). Elsewhere, `OPENPHOTOS_SCRATCH_DIR` is not a tmpfs
by default. Either mount
a tmpfs there (`tmpfs: /scratch` in compose with `size:` for the largest video you accept, plus the
proxy; set `OPENPHOTOS_SCRATCH_DIR=/scratch`) or point it at the encrypted volume that also holds the
Postgres data (encryption design section 4.3). With disk encryption off, decrypted video can
survive on the disk after a crash until the next sweep. This amends the first draft of encryption
design 7.3 (a loopback range server so that the input never touches a file); the reasons are in the
amended table row there. Posters and proxies are encrypted before they leave the worker, like every
other object.

### Settings

`OPENPHOTOS_VIDEO_PROXY` (`on`/`off`), `OPENPHOTOS_VIDEO_PROXY_HEIGHT` (720; 1080 is the other
sensible value), `OPENPHOTOS_VIDEO_PROXY_CRF` (23), `OPENPHOTOS_VIDEO_PROXY_MAX_KBPS` (4000 or 8000),
`OPENPHOTOS_VIDEO_PROXY_PRESET` (`veryfast`), `OPENPHOTOS_VIDEO_THREADS` (2),
`OPENPHOTOS_VIDEO_MAX_DURATION_SECONDS`, `OPENPHOTOS_VIDEO_MAX_ORIGINAL_BYTES`,
`OPENPHOTOS_VIDEO_DIRECT_MAX_BYTES`, `OPENPHOTOS_VIDEO_DIRECT_MAX_KBPS`,
`OPENPHOTOS_VIDEO_PROBE_TIMEOUT_SECONDS`, `OPENPHOTOS_VIDEO_TRANSCODE_TIMEOUT_FACTOR`,
`OPENPHOTOS_VIDEO_MEMORY_MB`, `OPENPHOTOS_FFMPEG_PATH`, `OPENPHOTOS_FFPROBE_PATH` (use your own
build, for example an LGPL-only one, see `docs/design/codecs.md` section 6) and
`OPENPHOTOS_SCRATCH_DIR`.

### Rerunning and versions

The handler version is `VIDEO_VERSION` in `jobs/video.py` (poster position, proxy parameters,
direct-play rule). Change them, bump it and call `openphotos.jobs.rerun_stale(db, stage="video")`.
Settings such as the height or CRF are not in the version: to rebuild proxies after changing them,
enqueue the `video` stage for the assets you want redone.

### Development

Install ffmpeg (`apt install ffmpeg`, or any build with libx264). The tests generate their clips
with ffmpeg itself (colour bars and a sine, rotated, HEVC, 10-bit HDR, no audio, variable frame
rate, Matroska, truncated) and skip without it; CI installs it and sets
`OPENPHOTOS_REQUIRE_FFMPEG=1`, which turns a missing tool into a failure.

### Limits

No hardware transcoding, no HLS or adaptive streaming, one proxy size, no pairing of Live Photos
and motion photos (the still and the clip are two assets), no anamorphic (non-square pixel)
correction, no Dolby Vision profile 5 handling (it is tone mapped as HDR10 and may look off), and
the "one hour of 1080p in one hour" target has not been measured on the reference server (OP-033);
`veryfast` is chosen to leave room.

## Clips and pictures from large videos

`media/clips.py` takes single moments and short clips out of a video without fetching all of it. An
original can have tens of gigabytes, the bucket is far away and the disk is small. It is a
Python interface for other parts of the server; connected apps use it (`agents/video.py`,
`agents/links.py`).

```python
cuts = VideoCuts(settings)  # one for the whole process, for example on app.state
video = await load_video(db, keyring, user_id, asset_id)  # None: not theirs
clean = await must_clean(db, viewer_library=..., library_id=video.library_id, asset_id=asset_id)

sheet = await cuts.contact_sheet(store, video, max_bytes=100_000, count=16)
sheet = await cuts.frames(store, video, 61.5, 64, count=9, max_bytes=100_000)
clip = await cuts.clip(store, video, 60, 90, quality="preview", remove_location=clean)
response = DecryptedStream(clip.body, clip.body, status_code=200, headers={...})
```

* `contact_sheet` and `frames` give one picture (WebP, or JPEG with `jpeg=True`) of at most
  `max_bytes`, with several moments in reading order. The time is printed on each and is in
  `sheet.times`: it is that of the picture, not the one asked for, and rounded up, so that asking for
  it again gives the same picture. A contact sheet takes a key picture where one is close, because
  that is cheap. `frames` gives the exact moments; if everything in between would be too much to
  read or decode, it falls back to key pictures too.
* `clip` cuts without encoding, so a clip begins at the key picture before `start`:
  `clip.start` and `clip.length` are the real ones. `clip.size` is exact and known before the first
  byte. `preview` is cut from the 720p copy (or from the original where that is what plays),
  `original` from the original.
* `plan` takes what `clip` takes and says from the index alone what the clip will be, or refuses it
  in the same words. `None` for a file that would have to be packed first.
* Somebody has to end `clip.body`: read it to its end or `aclose` it. `DecryptedStream` of
  `media/delivery.py` does that when the client goes away too; Starlette's own `StreamingResponse`
  does not, and the turn would be taken until the 10 minutes are over.
* Release the database connection before the calls that read (`load_video` and `must_clean` are the
  only ones that need it).

### How it works

The index (`moov`) of the file is read with one to three ranged requests, wherever it is
(`mp4index.py`). It says which bytes hold which moment. Those are fetched in a few large ranges, up
to six at once (`ranges.py`). They become a new small file with an index of its own (`mp4cut.py`):

* for pictures it goes to ffmpeg through a pipe, bare pixels come back through another, and the
  decoder child makes the WebP. **No file is written**;
* for a clip that small file is the clip. No ffmpeg and no file: it is sent while it is read.

Files without such an index (Matroska, AVI, MPEG-TS, MPEG-PS, MXF, fragmented MP4, a clip across a
cut in an edit list) are read whole if that stays within the limit. ffmpeg packs them into a MOV or
MP4 in a scratch directory (rules: "Where the decrypted video lives") without encoding, and the
steps above go on with that. The directory goes when the call ends, or the clip has been sent or
closed.

**Why not a sparse file** with the index and the needed ranges filled in, for ffmpeg to read as if it
were all there? That was tried in CI
(ffmpeg 6.1, ext4, a file of 43 GB) and works: twelve pictures came out right, and the file took 74 MB
on the disk. It was not chosen because
* ffmpeg reads ahead into the holes and reports broken pictures every time, so a real fault cannot be
  told from the way it is done;
* it needs a file system with holes, and Cloudflare's documentation does not say which one its
  containers have. Without holes the first large video fills the disk;
* decrypted video lies on a disk for every call, and the original's metadata goes to ffmpeg and has to
  be kept out of the clip afterwards;
* each picture is a new start of ffmpeg (3.3 s for twelve, before anything is read).

### Limits

| | |
|---|---|
| Read from the bucket for one call | 300 MB of ciphertext, worked out before the pictures are read |
| Calls at a time in one process | 2; the third waits up to 20 s, then `Busy`. A clip counts until its last byte is sent or it is closed, at most 10 minutes |
| A clip | 60 s, plus what comes before `start` up to the key picture (at most 30 s) |
| Pictures on a sheet | 64, and 6 billion pixels to decode for all of them |
| ffmpeg | 2 GiB of address space, 90 s, `nice`, `OPENPHOTOS_VIDEO_THREADS` |
| An index | 32 MiB |

Everything that is refused is a `ClipError` with a `code` and a sentence that may be shown:
`not_a_video`, `not_ready`, `outside_video` (with the length), `too_long`, `too_much` (with a length
that would do, for a clip), `cannot_decode` (cinema RAW too), `location_not_removable`, `busy`,
`no_room`, `expired` (a clip that was not fetched in time), `failed`. Errors of the bucket and of decryption
come through as they are.

### Location

A clip never has anything of the file's metadata, for anyone: the new index is written from nothing
and takes over only the decoder's settings, the rotation, the size and the language. So `udta`,
Apple's keys, XMP, chapters and timed metadata tracks have no way into it; only the first picture and
the first sound track are taken. With `remove_location=True` user data inside H.264 and HEVC pictures
(some cameras keep a position there), units of an unknown kind and unknown boxes in the sample
description go too. ProRes, VP8 and VP9 have no place for such data. For every other codec the clip is
refused (`location_not_removable`). The sound itself is not looked into. `must_clean` in
`sharing/cleaning.py` says whether it has to be done for a viewer.

### What it costs

Measured in CI (a GitHub runner, faster than a small container; the bucket answers after 260 ms, and
then as fast as the test can encrypt):

| | Time | Read | Requests | ffmpeg's memory |
|---|---|---|---|---|
| 43 GB, 4K H.264 of 80 Mbit/s: contact sheet of 12 | 3.0 s | 77 MB | 16 | 149 MB |
| 9 pictures within 2 s | 1.8 s | 19 MB | 6 | 151 MB |
| clip of 5 s from the original | 1.1 s | 57 MB | 10 | none |
| two calls for 9 pictures at once | 2.0 s | 38 MB | 12 | 299 MB |
| 720p copy, 3 min: contact sheet of 16 | 1.8 s | 11 MB | 18 | 80 MB |
| 16 pictures within 60 s | 1.6 s | 20 MB | 7 | 79 MB |
| clip of 60 s | 0.6 s | 25 MB | 4 | none |

The server itself holds up to 48 MB of a clip that is being sent (86 MB more than before in the 4K
case above). None of these wrote to the disk. `test_clips.py` prints the table's numbers again in
every run.

It runs in the api container: that one always answers, and the work is small. Playback and uploads
go first: ffmpeg runs with `nice`, and at most two calls work at a time. When self-hosting, the
api's `OPENPHOTOS_API_MEMORY` (1 GB by default) has to hold ffmpeg as well: about 150 MB a
call for 4K H.264. 8K and 10-bit HEVC in 4K were not measured and need more. Files that
have to be packed again need twice their size in the api's scratch space, which is its 64 MB `/tmp`
in the production `compose.yml`; larger ones are refused with `no_room` there.

### What it does not do

No encoding, so no smaller clip from an original and no exact start. No clip across a cut in an edit
list of a large file. The sound of a clip from a fragmented MP4 was 45 ms late in the tests (ffmpeg
packs it that way); from all other kinds it was exact to 1 ms. Pictures of anamorphic video come out as they are stored. A video of which
the index says something else than its pictures is refused or gives a strange picture, never more
than the limits.

## Uploads

Resumable, encrypted uploads with de-duplication (OP-023). Design: `docs/product-plan/03-architecture.md`
9.1 and `docs/design/encryption.md` 7.1. Code: `src/openphotos/uploads/` (`service.py`, `media.py`,
`runtime.py`, `jobs.py`), `api/uploads.py`, and the part protocol in `crypto/upload.py`.

Every route needs a signed-in user and finished key setup (409 `setup_incomplete` before that), and the
CSRF header on `POST`, `PUT` and `DELETE`. A session belongs to the user who created it: for anyone else
it does not exist (404). Files go into the user's own library; de-duplication is per library.

### Endpoints

| Method and path | Body | Answer |
|---|---|---|
| `POST /api/uploads/check` | `{"sha256": [hex, ...]}` (1 to 1000) | `{"known": {hex: assetId}}`: files the library already has |
| `PUT /api/uploads/file` | the raw bytes of a file no larger than one part, exact `Content-Length`; `X-OpenPhotos-File`: base64 of the JSON that `POST /api/uploads` takes, with `sha256` | 200 `{"state": "complete", "assetId", "duplicate"}` |
| `POST /api/uploads` | `{"fileName", "size", "mime"?, "sha256"?, "lastModified"?, "hints"?}` | 201 `{"duplicate": false, "assetId": null, "upload": Upload}`, or 200 `{"duplicate": true, "assetId", "upload": null}` when the declared SHA-256 is already in the library (nothing to send) |
| `PUT /api/uploads/{id}/parts/{n}` | the part's raw bytes, exact `Content-Length` | 200 `{"partNumber", "size", "sha256", "alreadyStored"}` |
| `GET /api/uploads/{id}` | | `Upload` (below) |
| `GET /api/uploads` | | your open sessions, newest first (resume after a reload) |
| `POST /api/uploads/{id}/complete` | | 200 `{"state": "complete", "assetId", "duplicate", "restored"}`, or 202 `{"state": "verifying"}`. While it is verifying, this starts the check again if it ran out of tries |
| `DELETE /api/uploads/{id}` | | 204; removes what the session stored. Idempotent |

`Upload` is `{"id", "state", "fileName", "size", "mime", "kind", "isRaw", "partSize", "partCount",
"receivedParts": [n, ...], "receivedBytes", "createdAt", "expiresAt", "assetId", "duplicate", "failure"}`.
`state` is `uploading`, `verifying`, `complete`, `failed` (see `failure`), `aborted` or `expired`.
`lastModified` (the file's last-modified time: ISO 8601, or Unix ms as `File.lastModified` gives it; no
zone means UTC) becomes the `metadata` job's `client_modified_at`, the last fallback for the capture date.
`hints` (`relativePath`, `tzOffsetMin`, `takenAt`) travel in the same payload. The capture time stays
unknown until that stage has read the file.

**Small files.** `PUT /api/uploads/file` stores a file in one request, without a session. A session costs
four requests and several times as many trips to the database, and with a database 230 ms away that is
most of the time a photo takes (`tests/uploads/test_one_request.py` counts both). The file is hashed and
compared with `sha256` before it is stored, encrypted with a new key on every try, and its asset, object
row and jobs are written in one transaction. There is nothing to resume: after a failure send it again;
if it had arrived after all, it is a duplicate. A proxy in front of the server must let this path have
the same body size as the parts (`deploy/Caddyfile`).

**Parts.** Part `n` (1-based) is bytes `[(n-1) * partSize, n * partSize)` of the file; every part but the
last is exactly `partSize` bytes (8 MiB by default, larger for files that would need more than 10,000
parts: always use the `partSize` the session returns). Send them in ascending order, several at once if
you like. In a file of three or more parts, part `n` is stored once the server has seen part `n - 1`: one
that arrives early waits up to 20 seconds for it and is then answered with 503 `previous_part_missing`. A part counts as received when its `PUT` returns 200; `receivedParts` and `receivedBytes` include
only those.

### Error codes

Errors are `{"detail": {"code", "message", ...}}`.

| Status | Code | Meaning and what the client does |
|---|---|---|
| 400 | `file_name_invalid`, `part_number_invalid`, `part_size_invalid` (`expectedBytes`), `part_incomplete`, `length_invalid` | Fix the request; `part_incomplete` (the connection dropped mid-part): send the part again |
| 404 | `upload_not_found` | Not yours, or never existed |
| 409 | `part_mismatch` (`partNumber`) | A part was re-sent with **different** bytes: the file changed while uploading. The session is cancelled; hash the file again and **start a new session** |
| 409 | `upload_failed` (`failure`) | The session was cancelled earlier (`part_mismatch`, `hash_mismatch`, `integrity`, or `bucket_parts`: the bucket cannot assemble what was sent): start a new session |
| 409 | `bucket_refused` | The bucket refused the request for good (its error code is in the server log). Trying again does not help until somebody has looked at the bucket; the session stays open |
| 409 | `hash_mismatch` | On complete: the file's SHA-256 is not the one declared at create. Nothing was stored; re-hash and start again |
| 409 | `parts_missing` (`missingParts`) | On complete: send these parts first |
| 409 | `upload_not_active`, `upload_complete` | The session was aborted or already completed |
| 409 | `setup_incomplete` | Keys are not set up yet |
| 410 | `upload_expired` | Past `expiresAt`: start a new session |
| 400 | `file_info_invalid` | `X-OpenPhotos-File` is missing or not valid |
| 400 | `hash_required` | A file sent in one request must name its `sha256` |
| 413 | `too_large_for_one_request` (`maxBytes`) | The file needs a session |
| 411 | `length_required` | Send `Content-Length` (no chunked parts) |
| 413 | `file_too_large` (`maxBytes`), `part_too_large` | Over `OPENPHOTOS_UPLOAD_MAX_FILE_BYTES`; or the body ran past `Content-Length` |
| 415 | `unsupported_media_type` | Not a supported photo, RAW or video type (below) |
| 429 | `too_many_uploads` (`limit`), `rate_limited` | Too many open sessions, or too many requests: wait `Retry-After` seconds and queue the rest |
| 502 | `storage_integrity`, `upload_damaged` | The bucket returned something wrong; start again |
| 503 | `storage_not_configured` | No bucket is connected yet: retrying does not help until the owner connects one. `storage` in `GET /api/library` says the same before an upload is tried |
| 503 | `credentials_unreadable` | A bucket is saved, but this server's master key does not open its credentials: the owner must restore the key or enter the credentials again |
| 503 | `storage_unavailable` | The bucket did not answer or had a passing problem: retry after `Retry-After` |
| 503 | `previous_part_missing` (`partNumber`) | The part before this one has not arrived: send this one again after it |

### Client algorithm

```
for each file (a few files at a time):
    sha = SHA-256 of the file (streamed; Web Crypto or a wasm hasher)
    (batch) POST /uploads/check with many hashes; skip the known ones
    if it is no larger than a part (8 MiB): PUT /uploads/file -> done, or 404, 405 or 413 -> go on
    r = POST /uploads {fileName, size, mime, sha256: sha, lastModified}
        429 -> wait Retry-After and try again; other files keep going
        r.duplicate -> done (r.assetId)
    keep r.upload.id with the file's identity (name, size, lastModified) for resume
    send the parts not in receivedParts, 3 or 4 at a time, each retried with backoff:
        PUT /uploads/{id}/parts/{n}       progress = sum of `size` of the 200 answers
        409 part_mismatch -> the file changed: re-hash it and start a new session
        410, 409 upload_failed -> start a new session
    POST /uploads/{id}/complete
        202 -> poll GET /uploads/{id} every few seconds until complete or failed, and complete it again
               once a minute, in case the check had stopped
        409 parts_missing -> send missingParts, then complete again
on reload: GET /uploads (or GET /uploads/{id}) and continue with the parts not in receivedParts
```

Declaring `sha256` is optional but recommended: it is what makes a known file cost no upload, and it lets
the server prove that the stored file is the one the client read.

### Limits

| Variable | Default | Meaning |
|---|---|---|
| `OPENPHOTOS_UPLOAD_MAX_FILE_BYTES` | 64 GiB | Largest file |
| `OPENPHOTOS_UPLOAD_PART_SIZE_BYTES` | 8 MiB | Part size (a multiple of 64 KiB; at least 5 MiB on S3) |
| `OPENPHOTOS_UPLOAD_SESSION_TTL_HOURS` | 168 | How long a session can be resumed (at least 24) |
| `OPENPHOTOS_UPLOAD_MAX_SESSIONS_PER_USER` | 32 | Open sessions per user; beyond it 429 `too_many_uploads` |
| `OPENPHOTOS_UPLOAD_MAX_PARALLEL_PARTS` | 16 | Part requests held in memory at once per API process; the rest wait. The web app sends up to 8 per person. A part of 8 MiB takes 16 to 24 MiB, so 16 of them take up to about 400 MiB |
| `OPENPHOTOS_UPLOAD_INLINE_VERIFY_MAX_BYTES` | 64 MiB | See "Whole-file hash" |
| `OPENPHOTOS_UPLOAD_RATE_CREATE_PER_MINUTE` | 600 | Creates, checks, completes and aborts per user per minute, per process |
| `OPENPHOTOS_UPLOAD_RATE_PARTS_PER_MINUTE` | 1200 | Part requests per user per minute, per process |

The file extension decides the type; a declared MIME type must be generic (empty,
`application/octet-stream`) or of the same family, or the request is refused. Photos: JPEG, PNG, GIF,
WebP, TIFF, HEIC/HEIF/HIF, AVIF. RAW (stored as photos with `isRaw`): DNG, CR2, CR3, CRW, NEF, NRW, ARW, SRF,
SR2, RAF, ORF, ORI, RW2, RAW, RWL, PEF, PTX, SRW, X3F, 3FR, FFF, IIQ, ERF, KDC, DCR, K25, MRW, MOS, MEF, GPR.
Video: MP4, M4V, MOV, MKV, WebM, AVI, MTS/M2TS/M2T/TOD, MPG/MPEG, MXF, 3GP/3G2, and stored without a preview
BRAW, R3D, CRM and NEV. The content itself is checked by the pipeline stages, not here. The table is
`uploads/media.py`; the web app's list (`src/upload/files.ts`) must be the same, which
`src/upload/formats.test.ts` checks.

Memory: a part request holds about two parts (plaintext and ciphertext), so the default needs about
8 x 2 x 8 MiB per API process for part bodies, and at most 8 x 8 MiB more for parts that wait for the one
before them.

### How a part is stored (encryption design 7.1)

Each session has one object id and one data key, created at `POST /uploads`. The key exists only wrapped,
in the session's 108-byte OPHE header (`uploads.crypto_header`); it is never stored or logged otherwise.
For each part the server:

1. reads exactly `Content-Length` bytes into memory (never to disk);
2. hashes them and records the hash in `upload_parts` (insert if absent, committed) **before** encrypting:
   the write-ahead record;
3. if a record already existed with a different hash, refuses with 409 `part_mismatch` and cancels the
   session without encrypting anything. With the same hash, the part is either already stored (the answer
   says `alreadyStored: true` and nothing is written) or encrypted again to the identical ciphertext;
4. encrypts the part's 64 KiB chunks with nonces fixed by their position in the file (only the file's last
   chunk carries the final flag) and sends it as multipart part `n`; part 1 starts with the header. From
   three parts on, the ciphertext is cut into bucket parts of one size, which Cloudflare R2 requires: the
   last 108 bytes of each part (`upload_parts.carry`) go to the front of the next one.

So the bucket only ever sees one ciphertext per (key, nonce): AES-GCM nonce reuse cannot happen, even when
a client re-sends a part after a timeout or two requests race (the argument is in `crypto/upload.py`). The
assembled object is a normal OPHE v1 object, byte for byte what one-pass encryption would produce, and
`EncryptedStore` reads it whole or by range.

### Completion, de-duplication and the pipeline

`complete` assembles the multipart upload and takes the plaintext SHA-256 ("Whole-file hash"). If the
client declared one and it differs: 409 `hash_mismatch`, the session fails and the object is deleted. If
the library already has that hash: the answer is the existing asset with `duplicate: true`, and the new
object is deleted. Otherwise one transaction creates the `assets` row (`kind` photo or video, RAW as photo
with `is_raw`, capture time unresolved), the `stored_objects` row (role `original`, the header, both sizes)
and the first jobs: `metadata` and `thumb` at `PRIORITY_FRESH`, plus `video` at `PRIORITY_VIDEO` for
videos. Those stages arrive with later issues; their jobs wait in the queue until then.

**Whole-file hash.** When the API process saw every part in order it has a running hash, and completion
is instant. Otherwise (parallel or out-of-order parts, several API processes, a restart) the server reads
the object back, decrypts it (which also authenticates every chunk) and hashes it: inline up to
`OPENPHOTOS_UPLOAD_INLINE_VERIFY_MAX_BYTES`, above that in an `upload-verify` job while the session shows
`verifying` (202). Clients that send parts in parallel should expect 202 for large files, and poll.

### Abort, expiry and cleanup

`DELETE` aborts the multipart upload. Every session queues an `upload-cleanup` job for its expiry time;
the job expires the library's stale sessions (state `expired`) and removes the bucket leftovers of
aborted, expired, failed and duplicate sessions. A removal that fails (bucket down) is retried by another
job five minutes later. The worker must be running for expiry and `upload-verify`; it uses the same
bucket as the API (the saved connection, else `OPENPHOTOS_STORAGE_*`). Keep the bucket's
incomplete-multipart rule (S3) or `!mpu/` rule (GCS) longer than the session lifetime, as recommended
under "Connecting your bucket".

### Not here yet

* Rate limits and the running hash are per API process: with several processes the limits multiply and
  more completions hash by reading back.
* No presigned direct-to-bucket uploads: parts pass through the server, which encrypts them.
* No per-user storage quota; `OPENPHOTOS_UPLOAD_MAX_FILE_BYTES` bounds a single file only.

## Media delivery

Decrypting media delivery (OP-029). The browser talks to this server only: it reads each object from the
bucket, decrypts and verifies it chunk by chunk, and streams plaintext (encryption design 7.2). No
endpoint returns a bucket URL, a credential or a key. Code: `api/assets.py` (routes), `media/delivery.py`
(ranges, validators, headers, streaming), `media/access.py` (who may read).

### Endpoints

| Method and path | Answer |
|---|---|
| `GET` or `HEAD /api/assets/{id}/{variant}` | the decrypted file |
| `GET /api/assets/{id}` | `{id, fileName, mime, kind, isRaw, bytes, width, height, durationMs, previewStatus, previewError, variants, thumbs}`; `variants` maps each variant that exists to `{etag, size, mime, version}`; `thumbs` lists the thumbnails that exist, narrowest first, as `{variant, width, height, version, url}` for `srcset` ([Thumbnail sizes](#thumbnail-sizes)); `metadata` is what the viewer's info panel shows from the file (`cameraMake`, `cameraModel`, `lens`, `exposureTimeS`, `fNumber`, `iso`, `focalLengthMm`, `focalLength35mm`, `latitude`, `longitude`, `altitude`, each null when unknown, and the last three always null for another person's photo) and `albums` the reader's own albums holding it (`{id, name}`; a shared-album recipient sees none of the owner's) |

Query: `download=1` sends an attachment; `v=<version>` (see Caching).

The variant is a URL name; one table (`VARIANTS` in `media/delivery.py`) maps it to the `stored_objects.role`:

| Variant | Role | Type | Cache |
|---|---|---|---|
| `original` | `original` | the asset's own type | `private, no-cache, no-transform` |
| `thumb` | `thumb256` | `image/webp` | immutable at its version |
| `thumb_s` | `thumb_s` | `image/webp` | immutable at its version |
| `thumb_m` | `thumb_m` | `image/webp` | immutable at its version |
| `preview` | `preview2048` | `image/webp` | immutable at its version |
| `poster` | `poster` | `image/webp` | immutable at its version |
| `video` | `video720` | `video/mp4` | `private, max-age=86400` at its version |

`facecrop` is not served here (a crop belongs to a face, not an asset): `GET /api/faces/{id}/picture`, with
the same headers as a thumbnail. Roles are looked up per asset, newest
row wins, so a regenerated derivative takes over. A variant that does not exist yet (a lazy preview, a video
proxy not made, RAW or video before their stages exist) is 404, and so is an unknown variant. The detail
lists only variants that exist.

### Authorization

A signed-in user (`current_user_id`, the same dependency as the upload routes, which also makes sure the
library exists) and finished key setup (409 `setup_incomplete`). Only the owner of the asset's library may
read it, plus a recipient of a shared album for the album's assets that are not in the trash (and their
RAW+JPEG partners; see "Album sharing"). Another user's asset, an unknown id, a malformed id and a missing
variant all answer the same 404 `not_found`. The rule is in `media/access.py::can_read_filter`. The database
connection is released before streaming starts.

### Headers and rules

* `Content-Type` and exact `Content-Length` (plaintext); `Accept-Ranges: bytes`.
* **Range** (RFC 9110): a single range gives `206` with `Content-Range`; suffix (`-500`) and open-ended
  (`1000-`) forms work; an end past the file is clamped. A start past the end, or `bytes=-0`, gives `416`
  with `Content-Range: bytes */size`. **Several ranges, a malformed `Range` or another unit are ignored and the
  whole body is sent with `200`**: RFC 9110 14.2 allows it, and no target browser needs `multipart/byteranges`
  for media. Only the covering 64 KiB chunks are read from the bucket (one ranged `GET`).
* **ETag**: strong, `"<object id hex>-<library key version>"`. Objects are write-once, so the id names the
  bytes; it is not derived from the content, so it says nothing about plaintext equality across users. A
  regenerated derivative has a new object, and so a new ETag. Re-keying also gives a new ETag (one
  revalidation). `If-None-Match` (weak comparison, lists and `*`) gives `304`; `If-Match` that does not match
  gives `412`; `If-Range` is honoured only with the current strong ETag (a date or another tag sends `200`
  and the whole body). There is no `Last-Modified`.
* **Caching** (always `private`, never `public`): originals `private, no-cache, no-transform`. A derivative is
  `private, max-age=31536000, immutable` **only when the request carries `?v=<version>` equal to the current
  one** (`version` from the asset detail, which is the ETag without quotes), so a regenerated file has a new
  URL; otherwise (no `v`, or an old one) it is `private, no-cache` and revalidates by ETag (a cheap `304`). A
  video proxy is `private, max-age=86400` at its version. Decrypted plaintext is never cached on the server
  (design 7.3), so there is no in-process thumbnail cache; small derivatives can be kept as ciphertext
  (below). Responses do not vary by request header (nothing is negotiated on `Accept` or
  `Accept-Encoding`; the proxy does not compress media), so there is no `Vary` and every cache, the
  browser's included, keeps one copy per URL. Each of `thumb`, `thumb_s`, `thumb_m`, `preview` and
  `poster` is tested to answer `private, max-age=31536000, immutable` at its version.
* **Safety**: `X-Content-Type-Options: nosniff`, `Content-Security-Policy: default-src 'none'; sandbox`,
  `Cross-Origin-Resource-Policy: same-origin` and `Referrer-Policy: no-referrer` on every answer (including
  304 and 416). A file is shown inline only if its type is an image (not SVG), video or audio type; anything
  else, SVG and HTML included, is sent as `attachment` with `Content-Type: application/octet-stream`. The
  `Content-Disposition` is RFC 6266: an ASCII `filename=` fallback and an RFC 8187 `filename*`, with control
  characters, bidi marks, path separators and quotes removed. Inline responses name the file only for
  originals. Derivative downloads are named `<stem>-thumb.webp` and so on.

### Streaming

Memory is bounded (one or two chunks, plus the decryptor's read-ahead window; a 48 MiB object stays under
10 MiB of Python allocations in the tests). The first chunk is decrypted before the status line is sent, so a
missing object (502 `object_missing`), an unreachable bucket (503) or a damaged first chunk (500
`integrity_error`) are proper errors. A failure after that **resets the connection**, never ends it cleanly,
so the browser cannot take a cut-off file for a complete one (the length was promised). Writes are awaited,
so a slow client slows the bucket read (backpressure), and when the client goes away the upstream read is
closed immediately. Decryption runs on the event loop: AES-GCM in `cryptography` costs about 36 microseconds (design 7.4 benchmark)
per 64 KiB chunk and releases the GIL, so a thread hop would cost more than it saves.

### Ciphertext cache

A grid of 100 tiles is 100 bucket requests. The API keeps the **ciphertext** of small derivatives on
local disk (`storage/ciphertext_cache.py`), so each thumbnail is read from the bucket once:

* **What**: objects under `d/` (derivatives, never `o/`, the originals) whose stored size is at most
  `OPENPHOTOS_CIPHERTEXT_CACHE_MAX_OBJECT_BYTES` (512 KiB): `thumb`, `thumb_s`, `thumb_m`, and posters
  and previews that small. Video proxies and large previews stream from the bucket as before. `deliver`
  offers only derivatives, and the cache itself refuses everything else.
* **How**: a request for such an object reads the whole ciphertext through the cache (a miss makes one
  bucket `GET` and keeps the bytes), then decrypts and verifies it exactly as for a bucket stream.
  Ranges are cut from the cached object. The file is the OPHE object byte for byte, named by a hash of
  its bucket key, so the directory shows neither ids nor image bytes.
* **Encryption**: plaintext is never cached on the server (encryption design 7.3). The cache holds what
  the bucket holds and it is decrypted and authenticated on every hit (about 10 microseconds for a 12 KB
  thumbnail), so nothing on that disk is more sensitive than the bucket. The directory is mode 0700.
  Design 7.3 already described this cache; it now says what was built (default 2 GiB, configurable, off
  when no directory is set).
* **Bound**: `OPENPHOTOS_CIPHERTEXT_CACHE_BYTES` (default 2 GiB, at least 1 MiB). The least recently used
  files are removed when the total goes over; the order survives a restart (file modification times).
* **Invalidation**: a regenerated derivative has a new object id and so a new key; the old file is never
  asked for again and ages out. `CiphertextCache.evict(keys)` removes entries at once: the purge route
  calls it with the keys of the assets it marks (`app.state.ciphertext_cache`), the worker's purge job
  removes the files with `evict_files` (OP-031, "Trash, purge and storage"), and the delivery path
  calls `evict` when a cached file fails verification (and then reads the bucket once more).
* **Concurrency**: a file is written to a temporary name in the same directory and renamed into place,
  so a reader never sees part of one; a temporary file left by a crash is removed at start. Concurrent
  requests for an object that is not cached share one bucket `GET`, and a request that goes away does not
  cancel the read the others wait for. A failed write (disk full) is logged and the request is served
  anyway.
* **Off** when `OPENPHOTOS_CIPHERTEXT_CACHE_DIR` is unset (development, tests). `compose.yml` sets it to
  `/var/cache/openphotos` on the `api-cache` volume (docs/self-hosting.md, "Thumbnail cache"). One API
  process per directory.

Measured in `tests/media/test_thumb_cache.py` (40 thumbnails of 12 KB per screen, a simulated 20 ms bucket
round trip, on a Windows development machine): without the cache a screen is 40 bucket `GET`s and about
1.1 s, and a revisit costs the same again; with it the 40 `GET`s happen once and a revisit takes about
0.1 s (3 ms per tile, the HTTP stack included). Fifty simultaneous requests for one thumbnail do one `GET`.

### Limits

* A video opened directly in a tab is subject to the response CSP (`default-src 'none'` also blocks the
  browser's media element on a media document); `<img>` and `<video>` embedded in the app are not affected,
  and `?download=1` works.
* "Clear cached photos on sign-out" is not part of this change.
* No `/api/assets` listing yet (OP-030); the detail is per asset.
* `Last-Modified` and `If-Modified-Since` are not supported.

## Library API

What the web client reads and writes (OP-030). Every route needs a signed-in user and finished key
setup (409 `setup_incomplete`), is scoped to the user's library, and answers 404 `not_found` for an
asset or album of another library, exactly as for one that does not exist. Unsafe methods need
`X-OpenPhotos-CSRF: 1`. Bodies are camelCase.

### Endpoints

| Route | What |
|---|---|
| `GET /api/library` | `{assets, favorites, albums, syncToken, storage}` (assets not in the trash). `storage` is `connected`, `not_connected` (no bucket yet) or `unreadable` (saved, but it cannot be opened with this server's keys) |
| `GET /api/assets?limit=&cursor=&sort=&<filter>` | One page of the listing: `{items, nextCursor, syncToken}`. The filter (favorites, albums, dates, kinds, cameras, location, ...) and `sort` are in "Filters and facets". `limit` 1 to 500, default 100; 400 `bad_cursor` for a cursor this endpoint did not issue (the same in `POST /api/assets/query` and the trash) |
| `POST /api/assets/query` | The same with the filter as a JSON body plus `limit`, `cursor` and `sort`; `q` searches file names (case-insensitive substring). Search text goes in the body so it stays out of proxy logs |
| `POST /api/facets` | Counts per facet value for a filter, and the year and month histogram: "Filters and facets" |
| `GET /api/changes?since=<syncToken>&limit=` | Changes after a sync token: `{assets, removedAssets, albums, removedAlbums, next, more}`. 410 `sync_reset` when the token is ahead of the library (reload) |
| `GET /api/assets/{id}` | Detail (OP-029) plus `row`, the same row the listing returns |
| `PATCH /api/assets/{id}` | `{takenAt: {local, tzOffsetMin?, timeZone?}}` sets the capture date, `{takenAt: null}` restores the extracted one; optional `If-Match`; returns the row ("Correcting dates") |
| `POST /api/assets/dates` | Bulk date correction for up to 1000 ids: `set`, `shift`, `zone` or `revert` ("Correcting dates") |
| `PATCH /api/assets/{id}/location` | Sets (`{mode: "set", lat, lon}`), removes (`{mode: "remove"}`) or resets (`{mode: "reset"}`) where a photo was taken; optional `If-Match`; returns the row ("Setting locations") |
| `POST /api/assets/location` | The same for up to 1000 ids: `{assetIds, mode, ...}` ("Setting locations") |
| `POST /api/assets/location/suggestions`, `POST /api/assets/location/days` | Where the user's own photos of the same time, or of a day, were taken ("Setting locations"). They change nothing |
| `PUT` / `DELETE /api/assets/{id}/favorite` | Set or clear the favorite; returns the row and `ETag: "<rev>"`. Optional `If-Match: "<rev>"`: a stale revision answers 412 `conflict` with the current row in `detail.asset`. 503 `busy` (with `Retry-After`) if a processing job holds the row for more than 10 s |
| `POST /api/assets/trash` | `{assetIds}` (up to 1000) move to the trash; `{count}` moved. Listing the trash, restore and purge: "Trash, purge and storage" |
| `POST /api/assets/{id}/retry` | Re-queues the dead processing jobs of an asset and puts a failed preview and a failed video proxy back to `pending`; 409 `nothing_to_retry` |
| `GET /api/albums` | Albums with `count`, `cover` (`{assetId, thumb}`: the chosen cover, else the newest photo) and `coverAssetId` (the chosen one) |
| `POST /api/albums` | `{name, assetIds?}`, 201 |
| `GET` / `PATCH` / `DELETE /api/albums/{id}` | Read; rename or set `coverAssetId` (null: back to the newest photo); delete (the photos stay). The cover must be a photo in the album, a contributor's included: 422 `cover_not_in_album` for one of the owner's photos that is not in it or is in the trash, 404 for a photo the owner cannot see |
| `POST /api/albums/{id}/order` | `{assetIds, beforeId}`: move photos in the album's manual order ("Album order" below) |
| `POST /api/albums/{id}/assets`, `POST /api/albums/{id}/assets/remove` | `{assetIds}`; `{count}` added or removed. An id that is not a live asset of the library makes the add answer 404 |

A row is what a tile and the viewer need: `id`, `kind`, `mime`, `fileName`, `takenAt`
(`{local, tzOffsetMin, source}`: the wall clock as read, never converted to UTC), `sortKey`,
`uploadedAt`, `width` and `height` after orientation, `durationMs`, `thumbhash` (base64),
`color` (`#rrggbb`), `favorite`, `rev`, `previewStatus` (`pending`, `ready`, `failed` with
`previewError`, `unsupported`), `videoStatus` (videos only: `ready` once `/video` plays, `pending`
while the proxy is made, `failed`) and `variants`, a map of variant name to version for
`GET /api/assets/{id}/{variant}?v=<version>`. Only variants that exist are listed; for a video
whose original plays as it is, `video` carries the original's version. `location` is `{lat, lon}` in degrees
when the file has GPS, else null (OP-045, for the map); a row of another person's file in a shared album
never carries it. `bytes` is the original's size, and `cameraMake` and `cameraModel` the camera that took
it (null when the file names none), for the list view (OP-038).

### Album order

The manual order of an album (OP-041, `library/order.py`, migration 0022):
`album_assets.position`, a numeric that stays null until something is moved.

* **The order** is `position` ascending with nulls last, then when the item was added, then capture
  time, then id. So an album nobody has arranged is in the order photos were added (those added
  together by capture time), and new photos go to the end.
* **Reading it:** `POST /api/timeline/index` with `"sort": "album"` and exactly one album
  (`albumId` or one `albumIds`); 422 `album_sort_needs_album` otherwise. Every other filter
  applies. The `keys` column is still the capture time, so the items are not in key order. The
  listing (`GET /api/assets`) has no such sort.
* **Changing it:** `POST /api/albums/{id}/order` with `{assetIds, beforeId}` (1 to 1000 ids;
  `beforeId` null or absent: to the end). The moved photos keep the order they had among
  themselves. `{count}` says how many moved; ids not in the album are skipped. 409 `anchor_gone`
  when `beforeId` is no longer in the album, 422 `anchor_moved` when it is one of `assetIds`.
* **Who:** the owner and contributors, for any photo of the album. A viewer gets 403 `read_only`.
* **Cost:** a move writes the moved rows only, except that rows in front of the target that never
  had a position get one the first time. Positions are numerics, so there is always a value
  between two others and nothing is renumbered (except two equal positions, which a RAW+JPEG pair
  that came apart can leave: the album is then numbered again).
* **Pairs:** one item. It takes the displayed file's position (else its partner's), and a move
  writes both memberships.
* **At the same moment:** moves lock the album row, so they apply one after the other, each
  relative to the order it finds. Neither overwrites the other; for the same photo the later wins.
* A trashed photo keeps its position and returns to it. A photo removed and added again is new.
* Membership rows are not in the change log, so a move touches the album: the owner's feed, the
  `album` event of shared albums and the index ETag all change.

### RAW+JPEG pairs

The metadata stage links a RAW and the JPEG (or HEIF) shot with it (`assets.paired_with`, OP-027).
The library shows a pair as one item, the JPEG: listings, counts and album counts leave out a RAW
whose partner is live (`includeRawPairs=true` on `GET /api/assets`, or in the query body, lists it
too), and the change feed reports it in `removedAssets`. The JPEG's row has `pair`
(`{id, fileName, mime, isRaw, original}`) so the grid can badge it "RAW" and the viewer can offer
both originals; every row has `isRaw`. Favorites and album adds that name the RAW land on the JPEG,
membership recorded on either file counts for the pair, removing from an album removes both, and
moving the pair to the trash moves both files. If the JPEG goes to the trash by itself, the RAW is
listed on its own again.

### Order, ties and missing dates

The timeline is ordered by `(taken_at_sort desc, id desc)`. `taken_at_sort` is kept by a trigger:
the capture time as read (`taken_at_local`) or, until the metadata stage has run, the upload time as
a UTC wall clock. Files with no date anywhere get the upload time from the metadata stage anyway
(source `upload-time`), so an undated asset sits where its upload put it rather than at either
end. Equal timestamps (bursts, copies) break on `id` descending; ids are UUIDv7, so the later upload
comes first and the order is total. Trashed assets are never listed.

A cursor is the `(sortKey, id)` of the last row of a page (opaque base64url). It is a position in
the order, not an offset, so rows inserted or removed elsewhere do not shift later pages. The
partial indexes `ix_assets_timeline` and `ix_assets_favorites` serve both orders.

### Sync and the change log

Migration 0013 adds `library_changes` (the latest change per asset and album, with its sequence
number and `upsert` or `delete`) and `library_sequences` (each library's last number). Deferred
constraint triggers on `assets`, `asset_videos`, `albums` and `album_assets` write them at commit
time, so the counter row is locked only while a transaction commits. Within a library the numbers
are therefore dense and follow commit order: a client that has applied everything up to `n` misses
nothing by asking for `since=n`. The outcome is read from the current state at commit, so cascades
and several changes in one transaction come out right; trashed assets are `delete` (tombstones).
Records are compacted (one row per entity), so a client that was offline for a month gets at most
one record per thing that changed. Tombstones are kept; pruning them (with a "too old, reload"
answer) is a follow-up.

Every page carries `syncToken`, read before its rows: a change after it may already be in the page
(applying it again is harmless) and none before it is missing. The client keeps the token of its
first page and asks `GET /api/changes` from there, looping while `more` is true.

`rev` is incremented by a trigger when a user-editable field changes (favorite, caption, dates,
trash, file name, location). Processing results (dimensions, thumbnails, video facts) do not count,
so a favorite toggle does not conflict with a thumbnail finishing. `updated_at` follows any change.

### Correcting dates

OP-042. Code: `api/dates.py` (routes), `library/dates.py` (arithmetic, pure and unit-tested). Both
routes are owner only: they work on the caller's own library, so an asset that is not theirs (a
shared album's included) is a 404 (`not_found` in a bulk answer's `skipped`). Unsafe methods need
`X-OpenPhotos-CSRF: 1`. The original file is never touched; dates live in the database, and
sidecar export is OP-064.

**One photo.** `PATCH /api/assets/{id}` with `{takenAt}`:
`{takenAt: {local: "2023-07-14T11:02:00", tzOffsetMin: 120}}` sets the wall clock and the zone.
Instead of `tzOffsetMin` an IANA `timeZone` (`Europe/Berlin`) may be given; its offset is taken
at that wall clock, so daylight saving is right (a wall clock in the spring-forward gap gets the
offset before the change, one in the fall-back hour the first occurrence). Omit both to keep the
photo's own offset; `tzOffsetMin: null` says the zone is unknown. `{takenAt: null}` restores the
original. Optional `If-Match: "<rev>"`: a stale revision is 412 `conflict` with the current row in
`detail.asset`. The answer is the row with `ETag`. 422 for a bad body, a zone-qualified `local`,
an offset outside UTC-12 to UTC+14, an unknown zone, or a date outside 1900 to 2099
(`invalid_date`); 409 `no_original` for a revert when the extracted date is not known (the photo
was edited before the metadata stage ran). Reverting a photo that was never edited does nothing.

**Many photos.** `POST /api/assets/dates` takes `{assetIds}` (1 to 1000) and a `mode`:

| `mode` | Other fields | Does |
|---|---|---|
| `set` | `takenAt` as above | one wall clock for all |
| `shift` | `days`, `hours`, `minutes` (signed, not all zero) | moves each wall clock; the zone stays. It is wall-clock arithmetic, as a camera clock error is, so 01:30 plus an hour is 02:30 across a daylight-saving change |
| `zone` | `tzOffsetMin` or `timeZone`, and `keep`: `wall` or `instant` | `wall` keeps each photo's wall clock and assigns the zone; `instant` keeps the moment and moves the wall clock into the zone (a photo whose moment is unknown is skipped `unknown_instant`) |
| `revert` | none | back to the extracted dates |

The answer is `{count, skipped, syncToken}`: `count` is files changed (a pair counts two),
`skipped` lists `{id, reason}` for the photos that could not take the edit (`not_found`,
`no_date`, `unknown_instant`, `out_of_range`, `no_original`); the others are changed. The token
is read after the commit, to start `GET /api/changes?since=` from.

**Stored.** `taken_at_source` becomes `user` (confidence `high`) and `taken_at_utc` follows the
offset. The first edit copies the extracted date to `assets.taken_at_original` (`local`,
`tzOffsetMin`, `utc`, `source`, `confidence`); the metadata stage never overwrites a `user` date
but refreshes the copy, and a revert restores it and clears it. A row whose `takenAt.source` is
`user` carries `takenAtOriginal` (`{local, tzOffsetMin, source}`) when it is known.

**Pairs, order and sync.** A RAW+JPEG pair is edited together whichever file is named (the same
edit is applied to each file). The date columns bump `rev`, the timeline key follows them, and
the ordinary triggers record the asset and the albums that hold it, so the feed, the event stream
and the timeline index (new ETag) all show the move: a client patches the entry and re-sorts,
or refetches the index after a bulk edit.

### Setting locations

OP-047. Code: `api/locations.py` (routes), `library/locations.py`. Owner only, as "Correcting dates": the
routes work on the caller's own library, and someone else's photo is a 404 (`not_found` in `skipped`), with a
location or without. The original file is never touched.

**Edits.** `PATCH /api/assets/{id}/location` and `POST /api/assets/location` (with `assetIds`, 1 to 1000) take
a `mode`:

| `mode` | Other fields | Does |
|---|---|---|
| `set` | `lat`, `lon` in degrees | puts the photos there |
| `remove` | none | takes the location away; it stays away when the metadata stage runs again |
| `reset` | none | back to what each file says, which may be no location |

The single route takes an optional `If-Match: "<rev>"` (a stale revision is 412 `conflict` with the current row
in `detail.asset`) and answers the row with `ETag`. The bulk route answers `{count, skipped, syncToken}`:
`count` is photos changed (a RAW+JPEG pair is one), and a photo that already was as asked is in neither.
A pair is edited together whichever file is named; `reset` gives each file its own location back. The place
name (`place_id`) is assigned in the same transaction, so the next read has it.

**Stored.** `assets.gps_source` is `exif` (from the file) or `user`; `user` without a position is a location the
user removed. The metadata stage never overwrites a `user` position. What the file says is in
`asset_metadata.gps_original` (`{lat, lon, alt}`): the stage writes it, and the first edit does for photos read
before the column existed. `GET /api/assets/{id}` has `locationEdit` (`{original: {lat, lon} | null}`) when the
user set or removed the location, on their own photos only.

**Suggestions** are positions of the caller's own photos that have a real capture date (not the upload time or
the file's modification time). Nothing is ever assigned from one without an edit request.

- `POST /api/assets/location/suggestions` `{assetIds}`: `{suggestions, attribution}`, at most three, one per
  place, closest in time first, from photos taken within two hours of any of these by the wall clock. Each is
  `{lat, lon, place, personalPlaces, assetId, seconds}`; `seconds` is negative for a photo taken before.
- `POST /api/assets/location/days` `{days: ["2024-12-14"]}` (1 to 100): `{days, attribution}`, for each day whose
  photos with a location were all taken within 50 km, `{day, count, lat, lon, place, personalPlaces, assetId}`.
  Other days are left out.

**Shared albums.** A set, changed or removed location is known to exactly those who may know the photo's
location ("Location in shared albums"): the others get no event for it, and rows, details, filters and counts
stay as they were. Whose the position is (`locationEdit`) is for the owner alone. The file of a photo whose own
location was replaced or removed (or not read yet) goes to everyone else without it, also where the location is included, so that
a download does not say what its owner took back.

## Timeline index

OP-034. The web client lays the timeline out from one compact payload for the whole filtered
result, before it has a single row, then fetches rows and thumbnails only for what is near the
viewport. Code: `api/timeline.py` (routes), `library/timeline.py` (query, encoding, ETag). The
client side (decoder, layout worker, loader) is in `src/timeline/`; the layout algorithm is in
`docs/design/timeline.md`.

| Route | What |
|---|---|
| `POST /api/timeline/index` | The filtered timeline as `application/vnd.openphotos.timeline-index` (below). 304 with `If-None-Match` |
| `POST /api/assets/rows` | `{ids}` (1 to 500): `{items, missing, syncToken}`. `items` are library rows (the listing's fields) in the order asked, each id once; `missing` are the ids that are gone, in the trash or not readable |

Both need a signed-in user, finished key setup and `X-OpenPhotos-CSRF: 1`, like every POST.

**Body of `POST /api/timeline/index`.** The shared filter of "Filters and facets" (the listing's,
without paging) and `sort`. Every field is optional; unknown fields are refused (422). The table
below is the OP-034 subset, kept for reference: `albumId` and `kind` are now the lists `albumIds`
and `kinds`, which also take several values.

| Field | Meaning |
|---|---|
| `favorite` | `true`: the user's favorites only |
| `albumId` | An album the user owns or that is shared with them (404 otherwise), contributors' assets included |
| `q` | File-name search, case-insensitive substring, up to 200 characters |
| `includeRawPairs` | Also list the RAW of each RAW+JPEG pair (normally the JPEG alone shows the pair) |
| `kind` | `photo` or `video` |
| `takenFrom`, `takenTo` | On the timeline key, the capture wall clock: from inclusive, to exclusive. `YYYY-MM-DD` (midnight) or `YYYY-MM-DDTHH:MM:SS`; a time zone is refused (422), because the key has none. `takenFrom` must be before `takenTo` |

Access and contents are the listing's: the user's own assets that are not in the trash, or the
assets of a visible album; never an asset marked for purge; a RAW whose JPEG is live is left out
(unless `includeRawPairs`). The order is the listing's, `(sortKey desc, id desc)`, served by
`ix_assets_timeline`; the other orders use the indexes of migration 0019.

**Response headers.** `ETag` (strong; `"tl1-<32 hex>"`, with `-gzip` appended when the body is
gzipped), `Cache-Control: private, no-cache`, `Vary: Accept-Encoding`, `X-OpenPhotos-Sync-Token`
(also in the payload), and `Content-Encoding: gzip` when the client accepts gzip and the payload is
at least 1 KiB.

**ETag and 304.** The tag is a hash of the format version, the viewer's library, the filter and
the change sequence (`library_sequences`, see "Sync and the change log") of every library whose
changes can alter the result: the viewer's own, and for an album also its owner's and every
recipient's (a contributor's assets live in their own library). Any committed change to an asset,
its video facts or an album's membership moves one of those numbers, so an equal tag means an
equal payload. The sequences are read before the rows: a change committed in between may already
be in the payload, and the next request then simply gets a new one. `If-None-Match` is compared
weakly, and a tag with or without `-gzip` matches either encoding. **A browser never caches a
POST**: the client keeps the payload and the tag itself and sends `If-None-Match` by hand; the 304
then costs a few small queries.

**Why binary.** As JSON with parallel arrays, the ids alone (36-character strings) would be about
3.9 MB at 100 000 items, and every number would need parsing on the main thread. The binary form
is 29 bytes an item, needs no parsing (the browser views each column as a typed array over the
response buffer), and copies straight into the layout worker. gzip (stdlib, level 1) takes it to
about 18 bytes an item; the ids are random and do not compress at any level, so higher levels
cost two to three times the CPU for 4 % fewer bytes. Brotli would need a dependency for the same
reason to gain little.

### Format

Little-endian. A 32-byte header, then one column per field. Every column starts at an offset
that is a multiple of its element size, so it can be viewed as a typed array without copying.

| Offset | Size | Field |
|---|---|---|
| 0 | 4 | magic `OPTL` |
| 4 | 2 | version, `1` |
| 6 | 2 | flags, `0` (reserved) |
| 8 | 4 | `n`, items |
| 12 | 4 | `m`, videos among them |
| 16 | 8 | sync token (float64; a `GET /api/changes?since=` token, exact up to 2^53) |
| 24 | 8 | zero (reserved) |
| 32 | 16 n | `ids`: each asset id's 16 bytes (RFC 9562 byte order, as `uuid_send`) |
| 32 + 16n | 8 n | `keys`: float64, the timeline key (`sortKey`) as microseconds since 1970-01-01T00:00 of the *wall clock*, no time zone. Exact from 1685 to 2255 |
| 32 + 24n | 2 n | `aspect`: uint16, `round(log2(width / height) * 4096) + 32768` clamped to 1..65535 (1/256 to 256, 0.017 % per step); 0 while the size is unknown. Width and height are after orientation |
| 32 + 26n | 2 n | `color`: uint16, the dominant colour as RGB565; 0 when unknown (pure black is sent as 1) |
| 32 + 28n | n | `flags`: uint8, below |
| | 0 to 3 | zero padding to a multiple of 4 |
| | 4 m | video positions: uint32, ascending indexes into the item order |
| | 4 m | video durations: uint32, milliseconds (0 when unknown), in the same order |

The total is `align4(32 + 29 n) + 8 m` bytes: **2.94 MB for 100 000 items with 5 % videos**,
2.90 MB with none (`tests/library/test_timeline_units.py` measures a synthetic library shaped like
the owner's; the 100 000-row database test checks the same size end to end).

| Bit | Flag |
|---|---|
| 0 | video |
| 1 | favorite: the viewer's own; never set on another library's asset |
| 2 | RAW: the file itself is a RAW (a lone RAW, or a RAW listed with `includeRawPairs`) |
| 3 | pair: it has a live RAW+JPEG partner. On the displayed JPEG this is the "RAW" badge |
| 4-5 | preview: 0 pending, 1 ready, 2 failed, 3 unsupported |
| 6 | foreign: the asset lives in another library (an album shared with the user, or a contributor's asset in the user's album). Not the user's to favorite or trash |
| 7 | reserved, 0 |

Items are in timeline order: key descending, then id descending (bytewise, as Postgres compares
UUIDs). Group by the key without any time-zone conversion: it is `takenAt.local`, the wall clock
where the photo was taken (see "Capture date"), or for an asset not processed yet the upload time
as a UTC wall clock. Day `d` is `floor(key / 86 400 000 000)`.

There is no thumbnail version in the index: a thumbnail URL needs the row's `variants`, and the
client asks for the first 150 rows together with the index (`POST /api/assets/query`), so that the
first pictures wait for one answer and not for two in turn. When the app starts on Photos or Favorites
it sends both as soon as there is a session, while `/api/me` and the key state are still on their way;
the answers are dropped unless those say that this same user may open the library
(`src/store/early.ts`). Later it
fetches rows for the items near the viewport (`POST /api/assets/rows`) before it asks for
their thumbnails, one request for up to 500 tiles. The index carries what layout and placeholders
need: aspect, colour, the badges and the video length.

**Keeping it current.** The payload's sync token is where the client starts
`GET /api/changes?since=`. A changed row it receives becomes an index entry by the same rules
(`entryFromRow` in `src/timeline/indexStore.ts`); a `removedAssets` id leaves. Refetch (with
`If-None-Match`) after a bulk change, a `reset` event, an `album` event for the album shown, or an
album change in the feed when the filter is an album (membership is not in a row).

**Cost.** The query is one index scan of `ix_assets_timeline` for the library; aspect, colour and
flags are computed in SQL, so encoding is column-wise (`zip`, `array`, `bytes.join`) with no
per-row Python, and runs in a thread, as gzip does. The database test with 100 000 rows asserts
the server time and prints it with the plan in the CI log's warnings summary.

### Few round trips

The database may be 230 ms away, so a request is as slow as the number of its round trips.
`tests/auth/test_start_db.py` fails when one of those that an opening app waits for takes more: 3
each for the index, a page and rows by id (2 for an index that has not changed; one more for an empty
page, `library.listing.rows_and_seq`), 3 for the facet counts and 2 for the storage meter. The session
itself comes from the auth service, in one (auth/README.md, "Round trips").

- The session, its user and their library are read in one statement (`auth.session.load_principal`).
- A route marked `@reads_only` (`auth.deps`) runs each statement as a transaction of its own, without
  `BEGIN` and `ROLLBACK`. Such a route must not write.
- The API sets what large scans need (`db.session.SCAN_SETTINGS`) once per connection. On a PgBouncer
  port (6432) nothing lasts longer than a transaction: there every scan sets them itself, in an
  ordinary transaction, for a few more round trips. Use the direct port 5432.
- What a row needs from other tables is one statement for all rows (`library.rows`).

Bytes take time too, on the way out as well: a line that was idle carries 14 KB, waits for the other
side, then 29 KB, and so on. A page of 150 rows is about 137 KB of JSON, so routes marked `@compressed`
(`api.compress`: a page, rows by id, changes and facet counts) answer with gzip when the client accepts
it. The middleware touches nothing else: no stream, byte range, event stream or media. Caddy and
Cloudflare pass such an answer on; Cloudflare would compress the JSON for the browser by itself, but
only from its edge on, not on the way from this server to the edge.

## Filters and facets

OP-036. One filter model serves the listing, the timeline index and the facet counts, so a
timeline, a list, a scrubber and (later) a map filter identically. Code: `library/filters.py`
(the model and its SQL), `library/facets.py` (the counts), `api/filters.py` (the request
bodies), `api/facets.py` (the route). Migration 0019 adds the indexes.

| Route | Filter in | Order |
|---|---|---|
| `GET /api/assets` | query string (below) | `sort`, with `limit` and `cursor` |
| `POST /api/assets/query` | JSON body | `sort`, with `limit` and `cursor` |
| `POST /api/timeline/index` | JSON body | `sort` |
| `POST /api/facets` | JSON body | none: counts |

All need a signed-in user, finished key setup and, for POST, `X-OpenPhotos-CSRF: 1`.

### The filter

Every field is optional; the empty filter is the user's whole library. **AND across fields, OR
within a list.** The JSON body is camelCase; on `GET /api/assets` the same names are query
parameters, lists are repeated parameters (`years=2023&years=2024`, so a camera name may contain a
comma) and `bbox` is `west,south,east,north`.

| Field | Facet | Meaning |
|---|---|---|
| `takenFrom`, `takenTo` | date | The capture wall clock (the timeline key): from inclusive, to exclusive. `YYYY-MM-DD` (midnight) or `YYYY-MM-DDTHH:MM:SS`, no time zone |
| `years` | date | Years, as `[2023, 2024]`. Years and `months` OR together (as ranges on the key, so `ix_assets_timeline` serves them); the range and `onThisDay` then AND with them |
| `months` | date | `"YYYY-MM"` |
| `onThisDay` | date | `"MM-DD"` in any year (`02-29` is valid) |
| `kinds` | kind | Any of `photo`, `video`, `raw`, `screenshot` (below) |
| `cameraMakes`, `cameraModels`, `lenses` | cameraMake, cameraModel, lens | Exact values as the metadata stage normalised them (the values `POST /api/facets` lists). A lens of `""` is a camera with no lens recorded |
| `hasLocation` | location | `true`: has GPS; `false`: has none. Another person's photo counts as having none unless they included it (below) |
| `bbox` | location | `{west, south, east, north}` in degrees, for the map. Matches another person's photo only if they included its location. `west` greater than `east` crosses the antimeridian. ANDs with `hasLocation` |
| `placeIds` | place | Ids of `GET /api/places` as strings: a country or region takes everything in it, a personal place everything within its radius. Also `"none"` (no location: the same as `hasLocation: false`) and `"unnamed"` (a location with no named place there, or not looked up yet). Another person's photo counts as having no location unless they included it ("Places") |
| `fileTypes` | fileType | The stored MIME type, lower-cased: `image/jpeg`, `image/heic`, `image/png`, `video/mp4`, `image/x-canon-cr2`, ... |
| `orientations` | orientation | Any of `landscape`, `portrait`, `square`, `panorama` (below) |
| `favorite` | favorite | `true`: the viewer's own favorites. Never the owner's flags in a shared album |
| `albumIds` | album | Albums the user owns or has a share of (404 `not_found` for any other). Scope, see below |
| `uploadedBy` | uploadedBy | User ids; the uploader of an asset in a shared album is its contributor |
| `personIds`, `peopleMatch` | people | Ids of `GET /api/people`, and `any` (default) of them or `all` in one photo. The viewer's own photos and people only: 422 `people_not_here` with an album of somebody else. Matches nothing when people is switched off ("Smart search and people") |
| `tagIds`, `tagsMatch` | tags | Ids of `GET /api/tags`, and `any` (default) of them or `all` on one photo. The viewer's own photos and tags only: 422 `tags_not_here` with an album of somebody else. A tag that is gone matches nothing ("Tags") |
| `q` | none | Substring of the file name, or of the name of one of the viewer's own tags on it, case-insensitive, up to 200 characters. Not a facet: no counts |
| `includeRawPairs` | none | Also list the RAW of each RAW+JPEG pair |

`albumId` (one album) and `kind` (`photo` or `video`) from OP-034 are still accepted and merged
into `albumIds` and `kinds`; `GET /api/assets` still accepts `album`. New clients should use the
lists.

**Scope.** Without `albumIds` the scope is the user's own library, and what they see of the others' in the
shared library ("Shared library"; the listing takes `mine: true` to leave that out). With them it is the members of
those albums (several: OR), wherever they live: the owner's assets and every contributor's, as in
"Album sharing". Access is unchanged: the owner's library or an album the user can read. An asset
in the trash or marked for purge is never listed or counted, and a RAW whose JPEG is live is left
out (the pair is one item, the JPEG) unless `includeRawPairs`.

**Location and other people's photos.** In a shared album, a photo of another person's library is
to every location filter, facet and count a photo without a location, whether it has one or not
(OP-063), unless that person included locations ("Location in shared albums"). So
`hasLocation: true` and `bbox` never match it, `hasLocation: false` always does,
`withLocation + withoutLocation` still adds up, and no combination of filters tells a recipient
where it was taken or that the file knows. Places follow the same rule: `placeIds: ["none"]` is
exactly `hasLocation: false`, no other `placeIds` matches such a photo, and the place facet counts it under
`none` only. The rule is one function, `filters.location_visible`.
Every condition on coordinates, or on anything derived from them, must go through it. The timeline
index's ETag names the rule's version (`timeline.LOCATION_RULE`) and the choices that apply to the
viewer: raise the version when the rule changes, or clients keep an index made under the old one.

**Kinds.** `photo` and `video` are the asset's kind (a RAW is a photo). `raw` is a RAW file *or*
the JPEG of a pair whose RAW is live, so "RAW" finds a pair even though the JPEG shows it.
`screenshot` is a photo whose file name starts with `screenshot`, `screen_shot` (also
`screen shot`), `bildschirmfoto` or `capture d_cran`, case-insensitively: the metadata carries
no screenshot flag to read. The kinds overlap (a screenshot is also a photo), so their counts add
up to more than the total. `live` (Live Photos) and `burst` are not offered: nothing in the
metadata stage detects them yet, so asking for them is a 422.

**Orientation** is from the stored width and height after rotation, with a 2 % tolerance: `square`
when the sides are within 2 % of equal, otherwise `landscape` or `portrait`; `panorama` is a
side at least 2.5 times the other (a wide panorama is also a landscape). Items whose size is not
known yet (the thumbnail stage has not run) match none of them.

### Sort

`sort` on the listing routes and the index: `taken-desc` (default), `taken-asc`, `uploaded-desc`,
`uploaded-asc`, `name-asc`, `name-desc`, `size-desc`, `size-asc`. The name order compares the file
name case-folded with the database's collation (not the numeric "IMG_2 before IMG_10" order of
04-browse-sort-filter.md, which needs an ICU collation the database may not have); `size` is the
original's bytes. `id` breaks every tie, in the direction of the order, so every order is total
and stable. A cursor is `[key, id]` of the last row of the page for the order that issued it
(capture time, upload time, file name or size); a cursor of another order is a 400 `bad_cursor`,
and the default order's cursors are the same as before. In the timeline index the `keys` column
is the capture wall clock, except for `uploaded-*`, where it is the upload time as UTC epoch
microseconds; the response header `X-OpenPhotos-Index-Key` (`taken` or `uploaded`) says which.
The sort is part of the ETag.

### `POST /api/facets`

Body: the filter above (no sort, no paging). Answer:

```json
{
  "total": 6,
  "syncToken": "41",
  "facets": {
    "date": {"years": [{"year": 2024, "count": 3, "months": [{"month": "2024-07", "count": 1}]}]},
    "kind": [{"value": "photo", "count": 5}, {"value": "video", "count": 1}],
    "cameraMake": [{"value": "Canon", "count": 3}],
    "cameraModel": [{"make": "Canon", "value": "EOS R5", "count": 3}],
    "lens": [{"value": "RF24-70mm", "count": 3}],
    "location": {"withLocation": 2, "withoutLocation": 4},
    "place": {
      "countries": [{"id": "3017382", "name": "France", "customName": null, "countryCode": "FR", "count": 1,
        "regions": [{"id": "3012874", "name": "Île-de-France", "customName": null, "count": 1,
          "cities": [{"id": "2988507", "name": "Paris", "customName": null, "count": 1}]}],
        "cities": []}],
      "personal": [{"id": "...", "name": "Home", "count": 0}],
      "none": 4,
      "unnamed": 1
    },
    "fileType": [{"value": "image/jpeg", "count": 4}],
    "orientation": [{"value": "landscape", "count": 4}],
    "favorite": 1,
    "album": [{"id": "...", "name": "Trip", "count": 2, "own": true}],
    "uploadedBy": [{"id": "...", "name": "alice", "count": 6}],
    "tags": [{"id": "...", "name": "Beach", "count": 2}]
  }
}
```

`total` is what the whole filter matches (the number of items `POST /api/assets/query` pages
through). **Disjunctive faceting:** each facet's counts are computed with that facet's own
selection left out and every other facet applied, so a control shows what choosing another
value would give, and selecting a listed value (replacing the facet's selection by it) gives
exactly its count. The tests check this for 200 random filters, every value. Consequences:

* `date` is the histogram for the scrubber and the filter UI: years newest first, each with its
  months newest first, under every other facet but ignoring all date fields.
* `kind` and `orientation` always list all their values (0 included); `cameraMake`, `cameraModel`,
  `lens`, `fileType` and `uploadedBy` list the values that have items, and also a selected value
  nobody has, with 0, so a control can show it.
* `location` is `{withLocation, withoutLocation}`; `favorite` is the number of favorites.
* `place` is a tree, most photos first on each level. A country or region counts everything in it, so it can
  be more than its cities. `cities` of a country are those in no region (Singapore). `personal` lists all the
  viewer's personal places, 0 included. Selected places nobody is in appear with 0.
* `people` lists the viewer's own people that have items, without hidden ones and without groups that have
  no name and fewer than 3 photos; also a selected person nobody finds, with 0. Empty in somebody else's album.
* `tags` lists the viewer's own tags that have items, most first, and also a selected one that has none, with 0. A
  tag on either file of a pair counts for the pair. Empty in somebody else's album.
* `album` lists every album the user can see (own, and shared with them: `own` false), with the
  members that match the other facets, 0 included. An item is in an album through itself or its
  RAW+JPEG partner and a pair counts once.
* Counts count items as the listing does: the RAW twin of a pair is not counted, trash and purge
  are never counted.

### Validation

Unknown fields in a JSON body are refused with 422 `extra_forbidden` (the `loc` names the
field). `GET /api/assets` ignores query parameters it does not know, as a URL may carry some
(its known ones are validated the same way). Other mistakes are 422 with `detail[].type` as the code:

| `type` | Cause |
|---|---|
| `extra_forbidden` | An unknown field in a body |
| `invalid_month` | A `months` entry that is not `YYYY-MM` |
| `invalid_on_this_day` | `onThisDay` that is not a real `MM-DD` |
| `date_range_inverted` | `takenFrom` not before `takenTo` |
| `invalid_place` | A `placeIds` entry that is not an id, `none` or `unnamed` |
| `invalid_bbox` | `south` above `north`, or a `bbox` that is not four numbers |
| `literal_error` | A value outside a fixed list: a kind, an orientation or a sort |
| `timezone_naive`, `datetime_parsing`, `datetime_from_date_parsing` | A date with a time zone, or not a date |
| `greater_than_equal`, `less_than_equal`, `too_long`, `string_too_long` | A number or list out of range: a year 1 to 9998, 100 values per list, 50 albums, 200 characters of text, a coordinate beyond 90 or 180 degrees |
| `uuid_parsing` | An id that is not a UUID |

The body of a 422 never echoes the rejected values. 404 `not_found` is an album the user cannot
read, as for one that does not exist; 400 `bad_cursor` is a cursor this order did not issue.

### Indexes and cost

Migration 0019 (all partial on live assets, all led by `library_id`): `ix_assets_uploaded`,
`ix_assets_name` (`lower(file_name)`), `ix_assets_size` for the other orders (a backward scan
serves the opposite direction), and `ix_assets_camera`, `ix_assets_mime`, `ix_assets_uploaded_by`,
`ix_assets_gps` (latitude, longitude) for a selective facet, plus `ix_assets_paired_with` for the
RAW+JPEG partner lookups. Migration 0021 adds `ix_assets_place`. Dates use `ix_assets_timeline`. People are
found through `faces` (`ix_faces_library_id_person_id`), tags through `asset_tags`.

No extension is needed (decision Q21: managed Postgres, no superuser): only plain btree, partial and
expression indexes. File-name search (`q`) is a case-insensitive substring `ILIKE` evaluated over the
scope, not a trigram index (`pg_trgm` is an extension); at 100 000 assets that is a few tens of
milliseconds. If it ever needs more, the fallback is prefix search on `lower(file_name)`, which
`ix_assets_name` already serves. The statements run `SET LOCAL jit = off`, `work_mem = 64MB` and `plan_cache_mode = force_custom_plan`,
both settable by any role.

`POST /api/facets` is one statement: a materialised CTE with one narrow row per item (its facet
values and `miss`, a bitmask of the facets whose selection it does not satisfy), then a
`UNION ALL` of one aggregate row for the flag counts and one `GROUP BY` per grouped facet, each
reading the rows with `miss` 0 or only that facet's bit. The names of cameras, uploaders and places, the
sync token and whether the viewer has personal places come with it, so the database is asked twice: for
this and for the albums (more for a filter by album, person or personal place, and for each viewer with
people or personal places). The cost is one pass over the viewer's
live rows, whatever the number of facets or selections; albums are one membership join. The
bitmap-index fallback of 04-browse-sort-filter.md is not needed.

**Measured** (CI Postgres, `tests/library/test_facets_api.py::test_a_100k_library`, 100 000
assets in one library with 6 cameras, 20 albums and every facet populated; server time through
ASGI, p95 of 10 calls after 2 warm-up calls; the CI log's warnings summary prints the figures
with the plan on every run):

### Measured performance

A synthetic library of 100 000 assets (6 cameras, 20 albums, about a third with a location, a
few videos and RAW pairs), loaded by bulk insert into the CI Postgres, and
`tests/library/test_facets_api.py::test_a_100k_library` calls the HTTP endpoints. Each figure is
the p95 of rounds of 15 to 30 calls (eight different filters for facets); the test prints them in
the CI log ("TimingReport: 100k facets") on every run.

| Call | Target | Measured on CI (p95) |
| --- | --- | --- |
| `POST /api/facets`, eight filters mixed | 300 ms | 274 ms in a fast run, 440 ms in a slow one (with the place facet; 234 and 400 to 415 ms before it) |
| `POST /api/timeline/index`, one year (14 000 items) | 150 ms | 74 ms |
| the same, a camera and two years (9 500) | 150 ms | 67 ms |
| the same, videos only | 150 ms | 75 ms |
| the same, favourites sorted by upload date | 150 ms | 54 ms |
| the same, one album | 150 ms | 30 ms |
| the same, with a location (33 000 items) | 150 ms | 151 ms |
| the unfiltered index (100 000 items, OP-034) | | about 430 ms |

The filtered index meets its target. Facets meet it when the runner is fast and miss it when
the runner is slow: the shared CI machine changes speed by a factor of two between runs, and the
statement is one sequential pass over the library (about 55 to 100 ms of it for the scan and the
per-row flags) plus the aggregates. The test therefore asserts no milliseconds: it times a fixed
piece of work in between (`tests/library/speedkit.py`) and fails when a call takes more than
about twice its usual number of those. The figures are reported, not hidden. Getting
facets under 300 ms on a slow runner needs the per-row facet values kept in a summary table or
a materialised view; that is a later step if a library of this size turns out to need it.


## Trash, purge and storage

OP-031. The routes need a signed-in user and finished key setup, are scoped to the user's library,
and treat an id that is not in it like one that does not exist. Bodies are camelCase; unsafe methods
need `X-OpenPhotos-CSRF: 1`. The Trash page of the web client is built on exactly these routes.

### Endpoints

| Route | What |
|---|---|
| `POST /api/assets/trash` | `{assetIds}` move to the trash, with the other file of each RAW+JPEG pair; `{count}` files moved (OP-030) |
| `GET /api/trash?limit=&cursor=` | The trash, newest trashed first: `{items, nextCursor, total, retentionDays}`. `limit` 1 to 500, default 100; 400 `bad_cursor` |
| `POST /api/assets/restore` | `{assetIds}` (up to 1000) out of the trash, with partners; `{count}` files restored. Ids that are not in the trash are skipped |
| `POST /api/trash/purge` | `{assetIds}` delete permanently. **202** `{count}` files marked. Only trashed assets can be named; anything else is skipped |
| `POST /api/trash/empty` | Delete the whole trash permanently. **202** `{count}` files marked |
| `GET /api/storage/usage` | `{library, server}`: the storage meter (below) |

A trash `item` is a library row (the fields of `GET /api/assets`, see "Library API") plus
`trashedAt`, `purgeAt` (`trashedAt` plus the retention) and `daysRemaining` (whole days left,
rounded up, never below 0: 0 means the next hourly sweep takes it). Order is
`(trashedAt desc, id desc)`; a cursor is a position in that order, so it stays valid while items
are restored or purged. `total` counts items, a RAW+JPEG pair once. A pair is one item, the
JPEG, whose `pair` names the RAW (the RAW is listed on its own only if its JPEG is not in the
trash). `retentionDays` is `OPENPHOTOS_TRASH_RETENTION_DAYS` (default 30), so the page can say
"deleted after 30 days" without a second request.

**Pairs.** Trash, restore and purge always act on both files of a pair, whichever id is named: the
count is the number of files, so restoring one JPEG with a RAW answers `{count: 2}`.

**Live updates.** Trashing, restoring and purging go through the change feed and the event stream
that already exist (OP-030): a trashed asset is a `removedAssets` tombstone, a restored one comes
back in `assets` with a higher `rev`, a purged one is a tombstone that was already sent. The
albums that hold the assets are touched too, so `albums[].count` and covers reach clients in the
same feed (trashed assets are not counted in an album, and are counted again after a restore).

**Reading from the trash.** The owner can still open an asset in the trash (`GET /api/assets/{id}`
and its variants: the Trash page shows thumbnails, and the viewer opens a deep link). Nobody else
can, whatever way in sharing adds: `media/access.readable_asset` lets a non-owner read an asset
only if it is not in the trash, independently of `can_read_filter`. An asset marked for purge is
a 404 for everyone, the owner included, from the moment the purge is requested.

### Purge

`purge` and `empty` only set `assets.purge_requested_at` and queue a `trash-purge` job (one waiting
job per library); they return before any object is deleted. That mark is the work list. The job
(`library/purge.py`) takes up to 50 marked assets at a time and, in one transaction per batch:

1. locks the asset rows `FOR UPDATE SKIP LOCKED`. An asset a processing job is holding is skipped,
   and the job fails its attempt ("N asset(s) are busy") so the queue retries it with backoff;
2. deletes every bucket object listed in `stored_objects` for the assets: the original, every
   sized thumbnail (`thumb`, `thumb_s`, `thumb_m`), preview, poster, video proxy, RAW preview and
   face crop. A missing object is already gone (`ObjectStore.delete` never fails for those);
3. removes the derivatives from the ciphertext cache (see below);
4. deletes the `stored_objects` rows, then the `assets` rows. `album_assets`, `asset_metadata`,
   `asset_videos` and `jobs` go with them (`ON DELETE CASCADE`); `uploads.asset_id` and
   `albums.cover_asset_id` become null.

Objects first, rows last, so a crash anywhere leaves the rows and the mark in place and the retry
does the rest; running the job again with nothing left is a no-op. Tests cover a bucket failure
half way through a batch, a crash between the objects and the rows, objects that are already
missing, and a busy asset.

**Shared objects.** Object keys are random per stored object (`o/<2 hex>/<uuid>`,
`d/<2 hex>/<uuid>`) and `stored_objects.key` is unique, so two assets never share an object.
Upload de-duplication works on the plaintext SHA-256 within a library: the second copy becomes a
`duplicate` upload whose object the upload cleanup deletes and which never gets an asset. Purging
is nevertheless safe against sharing: a key that a `stored_objects` row outside the batch still
uses is not deleted.

**Adding a file again.** A file that is in the trash comes out of it when it is uploaded again:
`POST /api/uploads/check` does not report it, and creating the upload (or completing it, when no
hash was declared) restores the asset and answers `duplicate: true` with its id. A file that was
deleted for good but is still being purged cannot be added yet: creating the upload answers 503
`asset_being_deleted` with `Retry-After`, and so does completing an upload in that time. The session
keeps what was sent, so completing it again after the purge is all it takes. An upload that is being
verified waits by itself. An answer about a file that came out of the trash also has `restored: true`.

**Ciphertext cache.** The API evicts the derivative keys of the marked assets from its own
cache when the purge is requested (`CiphertextCache.evict`, so its in-memory index stays right).
The worker is another process: after the objects are deleted the purge job removes the cached
files from `OPENPHOTOS_CIPHERTEXT_CACHE_DIR` with `storage.ciphertext_cache.evict_files`, if the
worker sees the same directory (it does under the compose file's shared volume; without one there
is nothing for it to evict).

### Auto-purge

The worker arms recurring jobs (`jobs/periodic.py`; the queue itself has no scheduler): every five
minutes it checks which are due, with an advisory lock so several workers do not double-queue.
`trash-sweep` runs hourly for each library: it marks everything trashed more than
`OPENPHOTOS_TRASH_RETENTION_DAYS` ago (strictly more than; its pair partner with it) and queues a
purge, and it also queues a purge whenever marked assets are waiting (a lost job heals within the
hour). Each recurring stage keeps one job row per library that is put back in the queue, so no
row piles up per run. There is no per-user retention setting yet.

**Not after an older copy of the database was put back** (`library/trash_hold.py`): a photo that was
taken out of the trash after that copy is in the trash again, and its time may be over at once. Before the
sweep marks anything it looks for a restore by `openphotos backup restore`, or for a backup in the bucket
that `db_backups` does not list. If there is one the owner has not confirmed, nothing is marked, and
`trashHold` in `GET /api/admin/storage` says so. `POST /api/admin/storage/trash-confirm` with the same
`signs` ends it (409 `trash_hold_changed` if there are others by now); the answer is kept, so one restore is
asked about once. The purge a person starts is not affected, and neither are files marked before. If the
bucket cannot list its backups, nothing is marked. The listing is one request, and only when something has
expired.

Not covered: a copy that is newer than the last backup in the bucket, so normally less than a day old.
Nothing shows that it was put back, and a photo taken out of the trash in that time is deleted
when its time is over.

### Orphan sweep

Bucket objects under `o/` and `d/` that no row refers to (a crash between writing an object and its
row, a derivative that raced a purge) are found by `library/orphans.py`.

**An original (`o/`) without a row is never deleted**, however old it is. It may be a photo that a database
put back to an older copy has forgotten, and then the bucket has the only copy; neither the object nor
the database can prove the opposite. The sweep counts these files, and **Admin > Storage** tells the owner how
many there are, how large, from when, and how to get them back (`heldFiles` in `GET /api/admin/storage`).

**Bringing them back** (`library/bring_back.py`, job `bring-back`). Only when the owner starts it, with
`POST /api/admin/storage/bring-back` (202; while a run goes on it changes nothing). The job reads each such
file once, checks every chunk and computes the SHA-256, and gives it to `uploads.service.finalize`, which
creates the photo for the object that is already there. The bucket is only read.

* The library is the one in the file's header, so a photo goes back to the person who uploaded it, into an
  album "Recovered on <date>" of theirs. `bringBack` in `GET /api/admin/storage` has only counts.
* Lost with the rows: names (`recovered-<upload date>-<8 characters of the hash>.<type>`), albums, favorites,
  captions, corrected dates, and which JPEG belongs to which RAW. The type comes from the content, the date
  taken from the metadata as for any upload.
* Left as they are, and counted by reason: a second copy of a photo the library has (one in the trash stays
  there), a damaged file, and an unknown library, key or type.
* Files younger than `OPENPHOTOS_ORPHAN_GRACE_HOURS`, and those of an upload session that is not cleaned
  up, are not taken, as in the sweep. The owner can start it again later.
* One file at a time, streamed, at the lowest priority. Between two files it waits up to a minute while other
  jobs are due or someone uploads. After ten minutes it queues itself again.
* A file and the progress (`settings` row `storage.bring_back`) are one transaction, so after a crash it goes
  on with the file it was at. When the job has failed too often, `state` is `stopped`; starting it again goes on
  from there.
* It does not touch the hold on the auto-purge ("Auto-purge"): that ends when the owner confirms the trash.

A derivative (`d/`) can be made again from its original. It is deleted
only if it is older than the grace period, **never under 24 hours** (`OPENPHOTOS_ORPHAN_GRACE_HOURS`,
default 48, minimum 24), has no `stored_objects` row, and is not the `object_key` of an upload
session that still has to be cleaned up (`cleaned_at` null: open sessions, and finished ones whose
cleanup job has not run). `keys/`, `backups/`, `meta/` and
`models/` are never listed.

* The job `orphan-sweep` deletes. It runs every `OPENPHOTOS_ORPHAN_SWEEP_INTERVAL_HOURS` (default
  168, weekly; 0 turns the schedule off), once per server: a job needs a library, so its row
  belongs to the oldest library, but it covers the whole bucket.
* `openphotos storage sweep-orphans [--dry-run | --no-dry-run] [--grace-hours N]` is a **dry run
  unless `--no-dry-run` is given**: it prints up to 50 orphans with size and age, and a summary
  (`scanned`, `in use`, `too young`, `orphaned`, bytes).

Derivatives without a row are kept, whatever their age, if they were written while the database missed
something: between a backup and its restore, or around a backup that is in the bucket and not in
`db_backups` ([Encrypted database backups](#encrypted-database-backups)). The report counts them as
kept. If the backups or the originals cannot be listed, the sweep fails before it deletes anything.

Everything else that deletes from the bucket, and what it goes by:

| Code | Deletes | After an older copy of the database was put back |
|---|---|---|
| `uploads/service.py` `clean_bucket` | The file of a session that failed its checks, or a second copy whose first is in the bucket | Safe. An aborted or expired session never loses a finished file: it may have been completed since |
| `uploads/service.py` `_drop_unused` | An object the same request has just stored | Safe: the client is told that the upload failed |
| `library/purge.py` | Files of assets that are marked for deletion | Goes by the mark, not by a missing row. The auto-purge marks nothing until the owner has confirmed the trash (above) |
| `backups/service.py` `prune_backups` | Backups that `db_backups` lists, beyond the number to keep | Safe: backups it does not list stay |
| `keys/publish.py` `_delete_stale` | Key copies the database calls retired, or has a confirmed newer copy of | Safe: keys it does not know stay |
| `jobs/thumbs.py`, `tiles.py`, `video.py` | Derivatives they replace or have just written | Safe: never an original |
| `maps/registry.py` | Map files | Not affected: their list is in the bucket |

### Storage meter

`GET /api/storage/usage` answers `{library, server}`. `library` is the signed-in user's library;
`server` is every library on the instance for an owner or admin, else `null`. Both have:

| Field | Meaning |
|---|---|
| `originalBytes`, `derivativeBytes`, `totalBytes` | Ciphertext bytes in the bucket (`stored_objects.bytes`, what the bucket bills), by class: role `original`, and every other role. Includes what is in the trash and not yet purged |
| `photos`, `videos` | Live items, as the library lists them (not in the trash; a RAW+JPEG pair is one) |
| `trashItems`, `trashBytes` | Items in the trash (a pair is one), and the stored bytes of everything in the trash, a part of `totalBytes` |
| `objects` | Bucket objects |

`server` adds `libraries`. **No counters are kept**: the numbers come from a few small
aggregates in one statement, so they cannot drift from `stored_objects` and no writer has to maintain them. The byte
sums are index-only scans of `ix_stored_objects_usage` `(library_id, role) include (bytes)`, the
trash numbers follow the trash index and cost in proportion to the trash, and the counts scan the
library's live assets once (the same cost as `GET /api/library`). Bucket traffic for the last 30
days (OP-031's other bullet) needs request accounting in the storage layer and is not here.

Settings: `OPENPHOTOS_TRASH_RETENTION_DAYS` (30), `OPENPHOTOS_ORPHAN_GRACE_HOURS` (48),
`OPENPHOTOS_ORPHAN_SWEEP_INTERVAL_HOURS` (168). Migration 0015 adds `assets.purge_requested_at` and
the three indexes.
## Album sharing

An album's owner shares it by email with another person (SHR-5). **Everyone needs an account:**
there is no anonymous or link-only access. Recipients see a shared album only while signed in as
the account the album is shared with. An invite link creates an account and nothing else. The
security notes are in `docs/design/security.md`, "Album sharing".

| Route | Who | What |
|---|---|---|
| `POST /api/albums/{id}/shares` | owner | `{email, role?, includeLocation?, sendUncleaned?}` (`role` `viewer`, the default, or `contributor`; the last two: "Location in shared albums"). 201 for a new share, 200 when the email already had one (its role is updated, and its location settings if given). Body `{status, share, inviteUrl, inviteExpiresAt, emailSent}` |
| `GET /api/albums/{id}/shares` | owner | `[share]`, oldest first, pending ones included |
| `PATCH /api/albums/{id}/shares/{shareId}` | owner | `{role?, includeLocation?, sendUncleaned?}`; returns the share |
| `DELETE /api/albums/{id}/shares/{shareId}` | owner | Revoke, 204 |
| `GET /api/shared-albums` | anyone | Albums shared with the signed-in user, newest share first (`AlbumOut` with `role`, `ownerName`, `sharedAt`) |
| `PATCH /api/shared-albums/{id}` | recipient | `{includeLocation?, sendUncleaned?}`: the choice about the photos they added themselves; answers as `GET .../location` |
| `DELETE /api/shared-albums/{id}` | recipient | Leave the album, 204 |
| `GET /api/albums/{id}/location` | owner, recipient | `{files, notRemovable, unchecked, includeLocation, sendUncleaned}` about the asker's **own** files in the album: how many there are, how many cannot be sent without their location, and how many were not looked at yet. The last two are a recipient's own choice (null for the owner, who chooses per person) |

A `share` is `{id, email, name, userId, role, includeLocation, sendUncleaned, status, createdAt,
acceptedAt, inviteExpiresAt}`.
`status` is `active` (the person has an account and can see the album) or `pending` (waiting for
sign-up). `name` and `userId` are null while pending. `inviteExpiresAt` is set while a pending
share's link still works.

`POST /api/albums/{id}/shares`:

- The email is trimmed and lowercased. If an account has that email, the share is active at once
  (`status: "shared"`).
- Otherwise the owner and admins get an invite (`status: "invited"`). `inviteUrl` is the auth
  service's normal invite link (`<OPENPHOTOS_PUBLIC_URL>/invite#<token>`, member role, valid
  `OPENPHOTOS_INVITE_TTL_DAYS`, default 7). It is shown this once; only its hash is stored. The
  server writes the `invites` row itself, in the same transaction as the share, following the
  link contract of `auth/src/tokens.ts`. It does not call the auth service; see
  `sharing/invites.py` for why. Sharing again gives a fresh link and deletes the old one.
- Creating an account needs a recent sign-in: the session must be younger than
  `OPENPHOTOS_ELEVATED_SESSION_HOURS` (default 12), else 403 `reauth_required`. This is the same
  rule as the admin routes.
- A member sharing with an unknown email gets 403 `invite_required`, unless the operator sets
  `OPENPHOTOS_MEMBERS_CAN_INVITE=true`.
- When the invitee signs up through that link **with the same email**, the auth service attaches
  every pending share for the email to the new account in the sign-up transaction
  (`auth/src/accounts.ts::attachPendingShares`). Other unused invites made for those shares are
  deleted. A different email, or an invite that was not made for a share with that email,
  attaches nothing.
  Sharing again with an email that has an account by then also activates the share.
- Errors: 400 `cannot_share_with_self`; 403 `owner_only` (a recipient), `invite_required`,
  `reauth_required`; 404 (album not visible); 422 (bad email or role); 429 `rate_limited` with
  `Retry-After`. The limit is `OPENPHOTOS_SHARE_RATE_PER_MINUTE` (default 20) per user, burst
  included.
- `emailSent` is true when a notification mail was queued (SMTP configured, see below).

**Roles.** A viewer reads. A contributor also adds assets of their own library
(`POST /api/albums/{id}/assets`) and removes their own (`.../assets/remove` skips the others'
ids). Contributed assets stay in the contributor's library and count against it. The owner sees
them in the album and may take them out. A contributor may also change the album's manual order
("Album order"). Everything else on the album (rename, cover, delete, shares) is the owner's: 403
`owner_only`. A viewer adding, removing or reordering gets 403 `read_only`.

**What a recipient can read.**

- `GET /api/albums/{id}`, `GET /api/assets?album={id}` and `POST /api/assets/query {albumId}`
  work as for the owner. The album's `role` says `viewer` or `contributor`.
- Rows of other people's assets carry `favorite: false`: favorites are per user, and
  `?favorite=true` lists only the viewer's own.
- **Nothing says where another person's photo was taken** (OP-063), and the files they download do
  not either, unless that person included locations: "Location in shared albums" below.
- `PUT /api/assets/{id}/favorite` and trash act on the user's own library only (404 or
  `count: 0` for the owner's assets).
- Media (`/api/assets/{id}`, thumbnails, previews, video, originals) is readable for assets of
  albums shared with the user that are not in the trash, and for their RAW+JPEG partners.
  Nothing else of the owner's library is readable or listed: `/api/assets` without `album`,
  `/api/changes` and `/api/albums` stay the user's own library.
- A RAW+JPEG pair is one item, as in the library. Both originals download.

**Revoke and leave.** The share row is deleted. From that commit on, the recipient's media and
listing requests answer 404, a download link they hold stops working, and their event streams
stop following the album. The ciphertext cache sits below the access check, so a cached
thumbnail is not served either. What a contributor added leaves the album (it stays in their
library). A pending share's unused invite is deleted. Deleting the album deletes its shares.
Changing a contributor to a viewer keeps what they added. Each change writes an audit entry
(`album.share`, `album.share.role`, `album.share.location`, `album.share.revoke`,
`album.share.leave`, `invite.create`).

**Mail (optional).** With `OPENPHOTOS_SMTP_HOST` and `OPENPHOTOS_SMTP_FROM` set, a share queues a
`share-email` job on the worker. It sends one plain-text mail: "<name> shared the album <title>
with you: <link>". The link is the invite link for a new person, else
`<OPENPHOTOS_PUBLIC_URL>/albums/<id>`, which still needs signing in. The job tries 3 times. Mail
errors are logged and never fail the share. A share revoked before the job runs sends nothing.
The invite token sits in the job's payload until the job ends, however it ends (`jobs/queue.py`). Without
SMTP nothing is sent and the API returns the link for the sharer to pass on. Settings:
`OPENPHOTOS_SMTP_HOST`, `_PORT` (587; 465 means implicit TLS), `_USER`, `_PASSWORD`, `_FROM`,
`_STARTTLS` (true), `_TIMEOUT_SECONDS` (30). Set them on the api and the worker, with
`OPENPHOTOS_PUBLIC_URL`; the auth service gets only `OPENPHOTOS_MAIL=on`.

**Mails about an account** are `account-email` jobs (`auth/mail.py`): the link for a forgotten password and
the note that a password was changed, both queued by the auth service (`auth/src/forgot.ts`), and the owner's
test mail. A job without a payload does nothing, on purpose: see
[security.md](../docs/design/security.md#forgotten-passwords). Finished jobs of this stage are deleted after 7 days. All
mail goes through `openphotos/mail.py`, which turns an SMTP error into one of a few fixed words and the
three-digit code; the server's own text is not kept.

Owner only, with a session of the last 12 hours:

* `GET /api/admin/mail`: whether mail is on, with the host, the port and the sender. Never the user or the password.
* `POST /api/admin/mail/test`: 202 with the `id` of a test mail to the owner's own address; 409 `mail_off`, 429 after
  3 in a minute.
* `GET /api/admin/mail/test/{id}`: what came of it, with the reason if it was not sent.

### Location in shared albums

Who gets to know where a photo was taken is decided by the person whose library it is in, and it is
**off unless they switch it on** (OP-063). Shares from before the setting are off too (migration
0023). Four booleans on `album_shares` hold the choices:

| Column | API | Whose photos | For whom |
|---|---|---|---|
| `include_location` | `includeLocation` on the share | the album owner's | the person of that share |
| `send_uncleaned` | `sendUncleaned` on the share | the album owner's | the person of that share |
| `own_location` | `includeLocation` on `PATCH /api/shared-albums/{id}` | those the person of that share added | everyone in the album, its owner included |
| `own_uncleaned` | `sendUncleaned` on the same | the same | the same |

Nobody can choose for someone else: a contributor gets 403 on the owner's route, and the owner 404 on
the contributor's. A choice counts for the photo wherever that viewer sees it, so a photo in two shared
albums shows its location if either choice includes it. The other file of a RAW+JPEG pair follows the
one in the album. The rule is `sharing/location.py`; `filters.location_visible`, the rows, the detail
and the downloads all use it.

**While locations are not included**, rows carry `location: null`, the detail's `metadata` has null
`latitude`, `longitude` and `altitude` and its `place` is null, and the location and place filters,
facets and counts treat the photo as one without a location, whether it has one or not ("Filters and
facets"). No event says that only a photo's location changed. A date read from the GPS
clock shows the source `exif-other`, because `gps` would say that the file has a position. The
**UTC offset of the date stays visible**: without it the time would be wrong for the reader. It narrows
the place down to a time zone.

**Once they are included**, all of that shows in the album: the position, the `place`, the location and
place filters and facets, and the album's map. A change of the location alone is then an `album` event,
sent to the people who may know it and to nobody else (migration 0023, `op_album_notify_location`).
What stays private is what the owner calls places: their own names for places and their personal places
("Home") are never shown to anyone, with any setting. A recipient sees the name in the gazetteer, or their
own name for it. The list of places with its counts, visits and nearby places (`GET /api/places`) stays
the reader's own library, as the timeline and the main map do.

**Files are cleaned while they are sent.** `/original` (and `/video` when it serves the original,
because no proxy was needed or made) and ZIP archives give a recipient the file with the bytes that
hold the location overwritten. Nothing else changes: the length is the same, so `Content-Length`,
`Range`, `HEAD` and the ZIP's exact size work as before, and the compressed picture is byte for byte the
one in the original. The ETag differs from the original's. The stored original is never modified. No
cleaned copy is stored, because one would double the bucket for RAW and video libraries and have to
be made, purged and re-keyed along with every original. Finding the bytes is the only work, it reads
a file's headers and not its pixels, and it is done once:

- `media/scrub.py` plans the patches for one file: which ranges to overwrite, and with what. It knows
  JPEG (EXIF, XMP and extended XMP, IPTC, the pictures and video after the first image), TIFF and the
  RAW formats built on it, CR3, RAF, PNG, WebP, GIF, HEIC/AVIF, MP4/MOV and Matroska/WebM. It reads in
  blocks, never the whole file. The plan is then checked: the metadata reader must find no location in
  the patched file.
- `asset_location_plans` holds the result for each photo in a shared album: `clean`, `patched` or
  `unsafe`. The `location-check` job makes them when an album is shared or gets photos, and hourly for
  whatever is missing. Raising `SCRUB_VERSION` makes them all again.
- A file asked for before the job got to it is checked on the spot, up to 20 files in one request. More
  than that answers 503 `location_check_pending` with `Retry-After`. A file is never sent on the
  assumption that it is clean.

**Files that cannot be cleaned are not sent** (`unsafe`): 403 `location_not_removable`, for `/video` too.
A ZIP leaves them out and says how many: `leftOut` in the answer of `POST /api/downloads/links` and the
header `X-OpenPhotos-Left-Out`; with nothing left to send it is the 403. The person whose photos they
are is told how many there are (`GET /api/albums/{id}/location`) and can allow them as they are with
`sendUncleaned`. The recipient cannot. These are damaged files and files the server cannot
read to the end, and these types: AVI, MTS/M2TS, CRW, MRW, X3F, a DNG with the original RAW inside, and
fragmented MP4 with a data track (action cameras, drones).

**Limits.**

- Camera makers' private notes (MakerNote): Nikon's location block and Panasonic's place names are
  removed; a position another maker hides in an undocumented field is not found.
- Positions inside the picture data itself (H.264/HEVC user data, bytes of an MP4 no track claims) are
  not found.
- Words are not places: a caption, keyword or file name that names a town stays, and so does a
  signpost in the picture.
- Unknown data after a JPEG's picture is blanked rather than guessed at.
- Someone who inspects a cleaned file can tell that something was blanked, though not what.
- Files a person already downloaded keep what they had when the choice changes.

## Shared library

Off unless the owner switches it on. Then accounts with access to the whole library see each other's
photos. One module has the rule, `openphotos.sharing.library`; everything that reads photos builds
on its SQL, so each statement decides anew.

- **Who.** Owners and admins always; a member when `users.library_access` is `all`. `albums` (the
  database default) is somebody invited by sharing an album: they see the albums shared with them
  and nothing else, and their own uploads are seen by nobody except through an album. Both people need
  access: one to see, the other to be seen. A disabled account sees nothing; its photos stay.
- **What.** Everything not in the trash, not marked for purge, and not failed: timeline, listings,
  filters, facets, map, places, search by description and name, media, originals, clips, ZIP and `/mcp`. Rows
  of others say `mine: false` and `ownerName`. Read only: whatever writes compares the library and
  answers 404 for the rest, as before.
- **Never.** Favorites, tags, people and faces, the names of places, text in photos, suggestions,
  duplicates, smart albums, exports, uploads and usage stay each person's own.
- **Locations** are a second switch. Without it a photo of somebody else has no location in any row,
  filter or count, and files are cleaned as in "Location in shared albums". With it they are sent as
  they are, except where the owner of a photo set or removed its location: that one is cleaned. An album
  share that includes locations still does; the more generous of the two counts.

| Route | Who | |
|---|---|---|
| `GET /api/shared-library` | signed in | `{on, locations, notice}`. For an account with only albums always as if it were off |
| `POST /api/shared-library/notice` | signed in | they have read the notice |
| `GET /api/admin/shared-library` | owner (fresh) | `{on, locations, members}`, each member with `access`, and `fixed` when the role decides |
| `PUT /api/admin/shared-library` | owner (fresh) | `{on?, locations?, access?: [{userId, access}]}` in one transaction. Whoever is not named keeps what they have |
| `PUT /api/admin/users/{id}/library-access` | owner (fresh) | `{access}`; 409 `access_fixed` for the owner and admins |

The switches are `library.shared` and `library.shared_locations` in `settings`; changes are audited as
`library.shared`, `library.shared_locations` and `user.library_access`.

`Filter.libraries` holds the ids of the other libraries for a request. They are there for the planner (each
library's first rows come from its own index) and the ETag, never as permission.

**Live.** Triggers of migration 0034 `NOTIFY openphotos_sharing` when a switch, somebody's access or role,
or the set of libraries changes. A stream then reads again whose photos its user sees. It sends
`event: others` with `data: {}` when that is different, or when a photo in one of those libraries
changed, at most every three seconds: ask for the lists again. `GET /api/changes` stays the user's own library.

## Downloads

Several files as one ZIP (SHR-5), with the same access rules as media delivery.

| Route | What |
|---|---|
| `POST /api/downloads` | `{albumId}` or `{assetIds}` (exactly one, up to 10 000 ids); the archive as the body |
| `POST /api/downloads/links` | Same body; 201 `{url, expiresAt, leftOut}`, a link valid for `OPENPHOTOS_DOWNLOAD_LINK_SECONDS` (default 300) |
| `GET /api/downloads/{token}` | The archive for a link |

- The archive is `application/zip` with `Content-Disposition: attachment` (`<album name>.zip`,
  else `OpenPhotos (<n>).zip`), an exact `Content-Length` and `Cache-Control: no-store`.
- Entries are stored, not compressed: photos and videos do not shrink. Entries use data
  descriptors and UTF-8 names. ZIP64 is used per entry where a size or offset needs it.
- The writer is our own (`sharing/zipstream.py`, about 200 lines), so no dependency and no
  notice. It streams from decryption with flat memory, one 64 KiB chunk at a time.
- An album archive holds the album's assets that are not in the trash, contributors' included,
  and the RAW of every RAW+JPEG pair. A selection holds the named assets and their partners. If
  any named id is not readable, the answer is 404 `not_found` and nothing is sent.
- File names are the originals', made unique without regard to case (`IMG_1.JPG`,
  `img_1 (2).jpg`). Path separators become `_`.
- **File cap:** `OPENPHOTOS_DOWNLOAD_MAX_FILES` (default 10 000), else 413 `too_many_files` with the limit in the error body (`detail.limit`). `POST
  /api/downloads/links` counts the files when it makes the link, so the client hears it at once.
  There is no byte cap: the archive streams.

**CSRF and native downloads.** `POST /api/downloads` needs `X-OpenPhotos-CSRF: 1`, like every
POST, so it suits clients that stream `fetch` to disk. A browser's own download manager needs a
plain navigation. The client therefore asks `POST /api/downloads/links` (CSRF header, JSON) and
navigates to the returned `url`.

- The link is a random token (only its hash is stored, in `download_links`), tied to the user
  who made it and to what it names.
- It works only with that user's session cookie, so it is not a bearer credential. A leaked URL
  is useless without the session.
- It lasts five minutes and may be used again within that time (browsers retry).
- Access is checked again when it is used.
- A GET that only reads is not a CSRF risk. A cross-site page cannot mint a link without the
  header, and cannot read the archive.

## Export

Leaving with everything (OP-064): the originals with what OpenPhotos knows about them, as ZIP
archives anyone can open. Code: `export/` and `api/exports.py`; page: `src/export/` in the client.

| Route | What |
|---|---|
| `POST /api/exports/plan` | `{albumId}`, `{assetIds}` (up to 10 000) or neither (everything), and `partBytes` (default 1 GB, 1 MB to 1 TB). Answers `{exportId, started, parts: [{part, firstId, lastId, files, bytes}], files, bytes, albums, leftOut, missing}` |
| `POST /api/exports/links` | The same scope, `exportId`, `started`, `part`, `parts`, `firstId`, `lastId`, `leaveOut` (damaged photos to go without), `includePeople` and `includeText` (default false). 201 `{url, expiresAt, fileName, files, bytes}`; `bytes` is the archive's exact size |
| `GET /api/exports/{token}?...` | The part: `application/zip`, exact `Content-Length`, `no-store` |
| `GET /api/exports/{token}/progress` | `{state, sent, total, problem}`; `state` is `waiting`, `sending`, `sent` or `stopped`, `problem` the file it stopped at |

**Whose photos.** Only the caller's own library. Photos other people added to the caller's album are
left out and counted (`leftOut`), and an album shared with the caller is 404. So no rule about
location in shared albums applies: everything in an export is the caller's own, location included.
Also not included: the trash, place names, shares, and anything about how files are stored (object
keys, encryption headers and keys, tokens); a test looks for them.

**Parts.** A part is a range of asset ids (UUIDv7, so the order of upload), which later edits,
uploads and deletions do not move. The server stores nothing about an export, and any part can be
asked for again at any time without the others. A part closes at `partBytes` or 2 000 files; a file
is never cut, so one larger than `partBytes` is a part of its own. 1 GB takes about 7 minutes at
20 Mbit/s, since a single response on Cloudflare is not proven to survive 15 (docs/deploy-cloudflare.md
section 19). 409 `export_changed` when a part has grown past twice the file limit.

**Links** are download links (see "Downloads"): the caller's session only, five minutes to start.
The rest of the URL labels the archive; `people` and `text` in it say whether the caller's names of
people and the text in their photos are written.

**Memory and work.** Originals stream through the ZIP writer above. A part's rows and sidecars are
held, a few KB per photo. `test_memory_is_flat_for_20_gb` sends 20 GB through reading, decrypting
and zipping and allows 8 MB. No job is queued, so the worker is not woken. Progress is kept in the api
process's memory and is gone after a restart (404).

### Format

```
openphotos-2026-12-22-part-01/
  openphotos-export.json                 what is in this part, with SHA-256 sums
  README.txt
  photos/2024-05/IMG_0001.CR3            as uploaded ("no date" for photos without one)
  photos/2024-05/IMG_0001.CR3.json
  photos/2024-05/IMG_0001.CR3.xmp
  albums/Goa.json
```

- Names are safe on Windows, macOS and Linux (`export/names.py`): no separators, control characters
  or `<>:"|?*`, no reserved device names, at most 100 characters and 200 bytes, and unique without
  regard to case or Unicode form. The JSON sidecar has the name as it was.
- **JSON sidecar** (`format: "openphotos-photo"`, `version: 1`): `id`, `sha256`, `fileName`, `bytes`,
  `mime`, `kind`, `isRaw`, `pairedWith`, `favorite`, `takenAt` (`local`, `tzOffsetMin`, `utc`,
  `source`, `confidence`), `takenAtOriginal`, `location` (`lat`, `lon`, `alt`, `source`),
  `locationOriginal`, `locationRemoved`, `uploadedAt`, `width`, `height`, `durationMs`, `camera`,
  `albums`, `tags` (names), with `includePeople` `people` (names) and with `includeText` `text` (empty if there is none). `source: "user"` marks a correction; the `...Original` fields hold what the file says.
- **XMP sidecar**: `exif:DateTimeOriginal`, `photoshop:DateCreated`, the `exif:GPS...` fields,
  `xmp:Rating="5"` for a favorite, `openphotos:Favorite` and `openphotos:LocationRemoved`, and the tags as
  `dc:subject`, where other programs keep their keywords. With `includePeople` also `Iptc4xmpExt:PersonInImage`.
- **People** are in it only with `includePeople`, and only while the feature is on for the caller: the
  names of those who are named and not hidden (`library.people.names_in`), for a RAW those of its JPEG.
  Never vectors, boxes or face pictures. An import reads none of it and creates no people.
- **Text in photos** is in the JSON file only, with `includeText` and while the feature is on; for a
  RAW that of its JPEG.
- **Album** (`format: "openphotos-album"`, `version: 1`): `id`, `name`, `createdAt`, `cover`
  (SHA-256), `photosInAlbum`, `photosOfOthers`, and this part's `photos` in the album's order, each
  with `path`, `sha256`, `position` (a decimal string, or null), `addedAt` and `tie`. Sorting the
  photos of all parts by position (null last), then by `addedAt` plus `tie` microseconds, gives the
  album's order.

## Import

Bringing an export back, or a folder with sidecars (OP-064). The web client (`src/import/`) reads the
ZIP files or the folder in the browser and sends the photos through the normal uploads, so the same
limits, encryption, hashing and duplicate check apply. Two routes then put back what the user had
done; their code is `library/restore.py`:

| Route | What |
|---|---|
| `POST /api/imports/photos` | `{photos: [{assetId, favorite?, takenAt?: {local, tzOffsetMin, utc}, location?: {lat, lon, alt}, locationRemoved?, tags?}]}`, up to 500, with up to 200 names of tags each. Answers `{found}`, how many of them are in the library |
| `POST /api/imports/albums` | `{exportedId, name, createdAt?, cover?, photos: [{assetId, position?, addedAt?, tie?}]}`, up to 1 000 photos; a larger album is sent in several requests. Answers `{albumId, added}` |

- **An import only adds**, so it can be interrupted and run again, and parts can come in any order.
  Favorites are set, never cleared, and tags are added, never taken off. A date or place is written only where the user has not set one
  here, and an equal one is not marked as edited. An album that is still there keeps its name, cover,
  members and order, and gets the photos back that are missing from it.
- **Only what the user had set is sent.** Dates and places from the file (`source` other than `user`)
  are read from the file again by the metadata stage. For a photo without a date of its own the client
  sends the old stand-in date as the file's modified time.
- **An album that is gone** is made again with an id derived from the library and the exported id
  (`imported_id`), so all parts and later runs find the same one. An id that belongs to someone else is
  treated like one that does not exist.
- Only the caller's own photos can be named; other ids, and photos in the trash, are skipped. (A photo
  in the trash that is imported comes out of it: see "Uploads".)
- From XMP sidecars, which other programs write too, the client takes the date, the position,
  `openphotos:Favorite` and the keywords (`dc:subject`), which become tags. Dates and positions count as set
  by the user, since they may differ from the file. Keywords inside a photo itself (IPTC, or XMP in a JPEG)
  are not read, neither by an import nor by an upload.
- A tag that is there already, whatever its case, is used as it is spelled here. Names over 200 characters are
  left out by the client, and new tags beyond the limit of a library ("Tags") by the server; the rest of the
  photo comes back.

`tests/uploads/test_import_roundtrip.py` exports a library, deletes it from the database and the
bucket, imports it, and compares counts, albums, order, covers, favorites, tags, dates and places;
`e2e-stack/tests/journey.spec.ts` does the same with a real browser against the whole stack.

## Similar photos

Reviewing photos that look alike (OP-066). Code: `library/similar.py` and `api/duplicates.py`; page:
`/duplicates`, `src/duplicates/` in the client.

| Route | What |
|---|---|
| `GET /api/duplicates` | `{groups, totalGroups, totalPhotos, compared, waiting, shots}`: up to 500 groups of asset ids, the latest first. The client reads the rows it shows with `POST /api/assets/rows`. `shots` has the similar shots: `{state, groups, totalGroups, totalPhotos, unseen}` |
| `POST /api/duplicates/resolve` | `{keep, trash}`, up to 200 ids each, at least one to keep. Moves `trash` to the Trash, with the other file of each RAW+JPEG pair, and remembers that `keep` were kept together. Answers `{count}`, the files moved. All or nothing: 409 `keep_gone` when a photo to keep is no longer there, 422 `keep_and_trash` when one is on both lists |

- **Nothing is removed automatically.** Only `resolve` moves files, only to the Trash, and
  `POST /api/assets/restore` undoes it. The rows are locked and the photos to keep checked first, so
  two tabs that keep different photos cannot trash a whole group between them.
- **Two kinds of groups.** `groups` are nearly identical photos, by their hashes. `shots` are similar
  shots of one scene, by the vectors of smart search. A photo is in one group only. The client suggests
  one to keep in the first kind and chooses nothing in the second.
- **What is nearly identical.** The 64-bit dHash of the thumbnail (`assets.phash`) is compared. Up to 10
  different bits count for photos taken within 2 minutes of the group's last one, if both have a real
  capture time (bursts, brackets). Up to 3 count whenever they were taken (a resized or re-saved copy). A
  picture with almost no structure, such as a black frame, is compared only with its neighbours in
  time. Every photo of a group is within 10 bits of the group's first one.
- **What is a similar shot** (`ml/shots.py`): the photo's vector is at least `same` like the mean of a series
  that had a photo at most `window` seconds before. Both numbers are in `ml/manifest.json`; how they
  were found and how often they are right is in `docs/design/search-and-people.md`, section 7.4. Only real
  capture times count. Without the time, two sunsets would be one scene. A group of nearly identical
  photos goes into a series as a whole, with a copy that was saved later, and is then not listed by itself.
- **`shots.state`** is `off` when the operator or the owner has switched smart search off: the hashes
  decide alone. `loading`: the vectors are still being read (6 seconds a request at most, as in a search);
  ask again. Until then some of `groups` can still become part of a series. `unseen` counts photos that
  have no vector yet.
- **What is compared:** the caller's own photos outside the Trash. A RAW+JPEG pair is one photo.
  Videos are left out (a phone's motion clip looks like its photo). So is a photo whose thumbnail or
  metadata is not ready (`waiting`): until then a pair is not linked and would look like duplicates.
- **Kept groups.** Photos kept together share a `review_id` in `similar_reviews` (migration 0026) and are
  not shown again until another similar photo joins them, in either kind of group and whether smart
  search is on or off. A review does not touch the asset's row, so
  it moves neither its revision nor the change feed.
- **Cost.** One query reads the hashes and the API process compares them in a thread, one library at a
  time. Only hashes that share a 16-bit piece are compared, and the number per photo is capped.
  100 000 photos took 2 to 4 s on a busy laptop. No Postgres extension is needed.
- **Cost of similar shots.** One statement more, and what a search would read when the api has just
  started (`ml/index.py` holds the vectors, opened, for 15 minutes). A photo is compared with the series of
  the last `window` seconds, 32 at most. 100 000 photos took 2 to 3 s in CI, without the
  reading, and 45 MB beside the vectors that are held anyway.

## Smart albums

A filter with a name (OP-066). Code: `api/smart_albums.py` and the table `smart_albums` (migration
0027); page: `/albums/smart/:id`, `src/smart/` in the client.

| Route | What |
|---|---|
| `GET /api/smart-albums` | The caller's own, by name: `[{id, name, filter, sort, missingAlbums, createdAt, updatedAt}]` |
| `POST /api/smart-albums` | `{name, filter, sort?}`. `filter` is the shared filter ("Filters and facets"), only the fields that are set. 201, or 409 `too_many_smart_albums` at 200 |
| `PATCH /api/smart-albums/{id}` | Any of `name`, `filter`, `sort` |
| `DELETE /api/smart-albums/{id}` | 204. No photo is touched |

- **Nothing is stored about the photos.** The client sends the saved filter to the timeline, the facets
  and the listing like any other filter, so new photos are in it as soon as they match, and the rules
  for shared albums and for locations (`filters.location_visible`) apply each time it is opened.
- **It cannot be shared.** Every photo that matches later would be shared too, without anyone deciding
  so. It has a table of its own, so nothing that shares, exports or uploads into `albums` can reach it.
  Another user's id answers 404. To share the photos, add them to an album.
- **An album in the filter that is gone** (deleted, or no longer shared with the user) is listed in
  `missingAlbums`. The timeline answers 404 for such a filter; the page says so and offers to show it
  without that album. A personal place or a tag that was deleted matches nothing. When a tag is merged into
  another, the saved filters that use it follow.
- **Refused with 422:** no filter at all (`empty_filter`), tags or people together with an album of somebody else, and fields the filter bar cannot show
  (`filter_not_savable`: `bbox`, `includeRawPairs`, `albumId`, `kind`, a time of day in `takenFrom` or
  `takenTo`).
- The list has no counts or covers: each would be a query over the whole library.
- An export does not contain smart albums. A database backup does.

## Tags

The user's own words for their own photos. Code: `library/tags.py`, `api/tags.py` and the tables `tags` and
`asset_tags` (migration 0030); in the client `src/tags/`, page `/tags`.

| Route | What |
|---|---|
| `GET /api/tags` | `{items: [{id, name, count}]}`, by name. `count` is without the trash, and a RAW+JPEG pair counts once |
| `POST /api/tags/apply` | `{assetIds, add?, remove?}`: up to 1 000 photos, up to 100 names to add and 100 ids to remove. A new name makes a tag. Answers `{count, added: [{id, name}]}`; 409 `too_many_tags` when the library would have more than 5 000, and then nothing is changed |
| `POST /api/tags/selection` | `{assetIds}` (up to 1 000). Which tags are on them and on how many: `{photos, items: [{id, name, count}]}` |
| `PATCH /api/tags/{id}` | `{name, merge?}`. 409 `name_taken` with `tagId` when another tag has the name. With `merge: true` the photos get that tag instead and this one is gone. Answers `{id, name}` of the tag that is left |
| `DELETE /api/tags/{id}` | 204. The tag is taken off every photo |
| `GET /api/assets/{id}/tags` | `{items: [{id, name}]}` |

- **Private.** Tags belong to a library and only its owner sees them. They are in no row, detail, change or
  event, so nothing that a shared album sends has to leave them out. For a photo of somebody else
  `GET /api/assets/{id}/tags` answers an empty list, whether it has tags or not; `tagIds` with somebody
  else's album is refused (422 `tags_not_here`), `q` there matches file names only, and the facet is empty.
  Somebody else's tag answers 404. A person who may add photos to an album does not see their own tags in it either.
- **Names** are kept in Unicode form NFC, in one line, without control characters and outer spaces, up to 200
  characters. Two that differ only in case are the same tag, and the spelling that was there first stays. A
  tag without photos stays until it is deleted.
- **RAW+JPEG pairs** are one item: a tag is put on both files and taken off both, and one that is on either (they
  were tagged before they were paired) counts for the pair.
- **Changes are not in the change log**, because the feed of an album would tell others when somebody tags.
  The page that made a change loads its lists again; other open pages see it when they load theirs. An
  index that depends on tags (`tagIds`, `q`) carries their state in its `ETag`.
- **Deleting** a photo for good, a library or an account takes its tags along (foreign keys). A photo in the trash
  keeps them. Database backups contain them.

### Suggested tags

Words that smart search sees in the caller's own photos. A word becomes a tag only by the caller's answer. Code:
`ml/suggest.py`, `ml/tag_words.py`, `api/suggested_tags.py` and the tables `suggested_words` and `tag_refusals`
(migration 0033); in the client `src/tags/`, page `/tags/suggested/{word}`. How the words were chosen and how often
they are right: [section 11 of the design](../docs/design/search-and-people.md#11-suggested-tags).

| Route | |
|---|---|
| `GET /api/tags/suggested` | `{state, items: [{word, name, tag, count}], off: [{word, name, tag}]}`, the word with the most photos first. `state` is `ready`, `loading` (ask again in a few seconds; the counts are of what is in memory so far) or `off` (smart search is). `tag` is the one the caller has for the word, or null |
| `GET /api/tags/suggested/{word}?limit=` | `{word, name, tag, state, count, assetIds}`, the likeliest photos first, up to `limit` (200, at most 1 000). 404 for a word that is not on the list |
| `POST /api/tags/suggested/{word}` | `{yes, no, name?}`, up to 1 000 photos each. Those in `yes` get the tag, for those in `no` the word is not suggested again. `name` is for a new tag only. Answers `{count, tag}`; 422 `no_photos` or `yes_and_no`, 409 `too_many_tags` |
| `PUT /api/tags/suggested/{word}` | `{off}`. 204. Switches the word off or on for the caller's library |
| `GET /api/assets/{id}/suggested-tags` | `{items: [{word, name, tag}]}`, at most five, the likeliest first. Empty for a photo that is not the caller's |

- **The words** are in `ml/tag_words.json`: a key, the names that count as this tag, what is looked for, and a
  limit. `ml/tag_words.npy` (200 KB) has their vectors, so the text model is not loaded. Both belong to the pinned
  search model: with another one nothing is suggested, and a unit test fails. `tests/ml/make_tag_words.py` makes the
  vectors; the limits have to be measured anew then.
- **Translating:** the client has the names in `src/i18n/locales/en.tagwords.json`, by key. A new tag gets the name
  the client sends.
- **No job, no request to the bucket, no table for the result.** `VectorIndex.from_each` keeps what was found
  beside each block of vectors in memory, so only new vectors are compared. 100 000 photos took 0.9 s to compare and
  0.24 s to sort on a laptop, in a thread. A list takes two statements once the vectors are in memory, a photo one.
- **Which tag is meant:** the one the word has become (`suggested_words.tag_id`), so that a renamed or merged tag is
  found, then any tag with one of the word's names, whatever its case, accents and hyphens. A photo with any of
  them is not suggested.
- **"No"** is a row in `tag_refusals` for a photo and a word, for both files of a RAW+JPEG pair. Taking the tag off a
  photo counts as "no"; deleting the tag as a whole does not.
- Switching smart search off hides all of it. "Delete" for the search removes the vectors and with them every
  suggestion; tags and answers are the user's and stay.

## Connected apps

A person can connect Claude to their own photos. The whole picture, with the security section, is
[`docs/design/connecting-agents.md`](../docs/design/connecting-agents.md). Code: `openphotos/agents/`,
`api/agents.py`, the sign-in in `auth/src/connect.ts`; in the client `src/agents/`, page `/connect`.

| Route | What |
|---|---|
| `POST /mcp` | The MCP server. Takes an access token of the auth service and nothing else. 401 with `WWW-Authenticate` says where to sign in |
| `GET /.well-known/oauth-protected-resource/mcp`, `GET /.well-known/oauth-authorization-server/api/auth` | Discovery |
| `GET`, `HEAD /api/agents/files/{token}` | The file of a link: ten minutes, no session. `Range` works, but not for a clip |
| `GET /api/agents` | With a session: the address for the app, the owner's switch and one's own connections |
| `DELETE /api/agents/connections/{id}` | Disconnect. The next request of the app is refused |
| `PUT /api/agents/server` | `{on}`, the owner only |

- **Tools** are registered in `agents/registry.py` (`_MODULES`); `agents/look.py` and `agents/video.py` have those
  that read, `agents/organise.py` those that change albums, favorites and tags. They call the functions behind the
  ordinary routes. Do not write a query with access rules of its own there.
- **Links** to something other than the original are a new entry in `agents/links.py` (`KINDS`); a clip of a video is one.
- **Two `VideoCuts`** are on `app.state`: `agent_looks` for frames and plans, and `agent_clips` for clips, which
  keep their turn until they are sent.
- **Each request costs one statement** before the tool runs: person, connection, switch and key in one.

| Variable | Default | |
|---|---|---|
| `OPENPHOTOS_AGENTS` | `on` | `off`: there is no way in, and `/mcp` answers 404. Set the same for `auth` |

## Smart search and people

The contract is [`docs/design/search-and-people.md`](../docs/design/search-and-people.md); how vectors
are sealed is in [encryption.md, section 2.6](../docs/design/encryption.md#26-vectors-of-pictures-and-faces-and-text-in-photos).
Everything lives in `openphotos.ml`; `onnxruntime` and `tokenizers` are imported only when a model
is used, so nothing else starts slower.

| Module | What |
|---|---|
| `manifest.json`, `manifest.py` | The model of each feature: source, size, SHA-256 and licence of each file, thresholds in `settings`. Tests use `manifest.using(...)` |
| `files.py` | Fetches a file once, keeps it in the bucket under `models/<sha256>`, and checks size and hash at every load |
| `sessions.py` | Loaded models: shared, two threads, dropped after a few idle minutes |
| `vectors.py` | Normalise, float16, seal and open |
| `features.py` | The switches, what is still to do, and queueing it. Nothing is written down about what is missing: it is read from the rows that are there |
| `progress.py`, `prices.json` | Time and cost, and when the owner is asked first |
| `work.py` | The frame around one `embed`, `faces` or `text` job |
| `looking.py` | The pictures a job looks at, and their pixels from the sandboxed decoder |
| `siglip.py` | The input of the search model: 224 x 224 pixels, 64 tokens |
| `index.py` | The vectors of the libraries searched lately, in the api's memory, and the comparison |
| `search.py` | One search |
| `erase.py` | "Delete" |

**Routes** (`/api/ml`, section 7.1 of the contract): `GET` for state and progress, `PUT /server` and
`PUT /me` for the switches, `POST /notice`, `POST /search/delete`, `POST /people/delete`,
`POST /text/delete`.

**Stages.** `embed`, `faces` and `text` are registered with `quiet=True`: of all quiet stages six jobs run at
a time (`limits.QUIET_AT_ONCE`), and none starts while an upload, thumbnail, preview, video or backup job is
due (`stages.STAGES_AHEAD`). Only one of the six computes, inside `ctx.turn()`: the decoder, ffmpeg, the
model. The others wait for the database and the bucket meanwhile, which is most of the time a photo
takes when these are 250 ms away. What needs memory (pixels, frames) lives inside the turn, so six jobs need
no more than one, but for a preview each. While an upload is processed nobody gets a turn.
`tests/media/test_ml_pace.py` measures a photo at that distance. `ml-backfill` looks every 10 minutes, when a switch goes on and when a batch
is done, and queues 200 photos at a time. It first queues 20, whose time says what the rest costs: the time that
passes from the end of one job to the end of the next (`limits.Quiet.took`), and the processor time with that
of the decoder.
If that is more than $1.00 the state becomes `needs_ok` until the owner says to continue. A stage
whose feature was switched off ends as `cancelled` (`registry.NotWanted`); one whose model cannot be
fetched waits 10 minutes and keeps its attempts.

A handler must leave what `features.py` reads: an `embed` job that succeeds has written a vector of
the current model, and a `faces` job that succeeds leaves no face without one, except forgotten ones.

**The `embed` stage** looks at the 400 px thumbnail of a photo, and at three frames of a video
(at 1/6, 1/2 and 5/6 of it; one of a video under 2 s), from the proxy if there is one, else from the
original. A video that cannot be opened there has its poster. A video that is transcoded is queued
after that. The first job also puts the model's part for texts into the bucket, which is where the api
gets it: the api never asks the source.

**`POST /api/search`** (section 7.2 of the contract):

* One statement reads the switch, the counts, and for each library concerned how many vectors there
  are and the sum of their `seq`. If these are what they were, the vectors in memory are current.
  Otherwise the `seq` of all rows are read and only the vectors that are new. The first search after a
  start reads them all, 2000 at a time.
* A text is made into a vector while the database is asked. A request waits about 6 seconds at most for the
  model and the vectors. After that it answers with the name matches and `ready: false`; the loading
  goes on, and the next request finds more. No database connection is held while waiting for the model.
* Opening the model, opening vectors and comparing run in threads.
* The ids that come out of the comparison go through the conditions of the listing in one more
  statement, so the vectors decide the order and never who may see something.
* Memory: 1.5 KB for a vector, 256 MB for all libraries together, and about 350 MB for the text model (measured in CI). The
  vectors leave after 15 minutes without a search, the model after 5. Of a library with more than
  170 000 vectors the newest are compared.
* 60 searches a minute for each user. The text is not logged, and it is in the body, so in no access
  log either.
* The thresholds, and the phrases that a text is put into, are in the manifest's `settings`; section 7.2
  of the contract says how they work and what was measured. The CI job "ML models" prints the scores
  for a few pictures that anybody may use, and fails when a text no longer finds its picture. The
  vectors of the photos do not depend on these settings, so changing them makes nothing anew.

**Text in photos** (section 10 of the contract, with what was measured):

| Module | What |
|---|---|
| `jobs/text.py` | The `text` stage: one decode of the 2048 px preview, finding, and reading if something was found |
| `ml/text_lines.py` | PP-OCR around its two models, in numpy: the input, the places of the lines, cutting them out upright, and the letters |
| `ml/words.py` | How a text is cut into words that can be compared |
| `ml/photo_text.py` | Sealing, and the texts of the libraries searched lately in the api's memory |

* A photo without text gets a row, too (`text_enc` null), which says that it was looked at. A text is one
  sealed value for a photo, its lines apart by a line break.
* A search reads how many texts there are and the sum of their `seq` in the statement for the vectors, and
  then only the texts that are new, as for vectors. The ids found go through the conditions of the listing.
* Never put a text or a word of it into a log line, an error or an exception. `tests/library/test_text.py` looks.

**People** (section 7.3 of the contract):

| Module | What |
|---|---|
| `jobs/faces.py` | The `faces` and `people-group` stages |
| `ml/people.py` | The faces of a library from the database into the engine and back, suggestions, and queueing the grouping |
| `library/people.py` | Lists, and what a user decides: every write of a correction is here |
| `api/people.py` | The routes |

* `faces` reads the preview, asks the sandboxed decoder for its pixels, and encodes all face pictures of a
  photo in one more decoder process (`sandbox.webps`). Vectors, rows and pictures are written in one
  transaction; the new objects go again if it does not commit, and the old ones after it does.
* Nothing is decoded twice for a photo: `embed` looks at the 400 px thumbnail, `faces` at the preview. Of a
  video each of the two takes its own three frames.
* The worker keeps the models of all features in memory while there is work, and only one of these jobs
  computes at a time. Search and people together take about 560 MiB, with the largest pictures there are. With text
  in photos the process takes at most 1.7 GiB, and no more after many photos than after a few. The CI job "ML models"
  measures all three and fails above 2 GiB.
* `people-group` has one job row for a library, which each `faces` job pushes back a little. It loads the
  vectors 5000 at a time (about 600 bytes for a face in memory), compares in a thread, and writes with one
  statement that only touches faces that still have nobody. A grouping that was not wanted when its time came
  is queued again by `ml-backfill`.
* A request compares nothing, except for suggestions: from up to 40 faces of each person and the 4000 best
  that have nobody. It takes two statements besides the one for the session.
* Who is in a photo changes without a change in the library's sequence. So a filter with people carries a
  number for the photos they are in (`api.filters.prepare_filter`), and the timeline's `ETag` includes it.
* What nobody needs any more (`people_merges` after a minute, groups without a name and without a face) is
  deleted by `ml-backfill`.

| Variable | Default | Meaning |
|---|---|---|
| `OPENPHOTOS_SMART_SEARCH` | `on` | `off`: no routes, no jobs, no download |
| `OPENPHOTOS_FACES` | `on` | the same for people |
| `OPENPHOTOS_TEXT` | `on` | the same for text in photos. `on` only lets the owner turn it on (`features.TEXT_ON_BY_DEFAULT`) |
| `OPENPHOTOS_WORKER_PRICE` | unset | An entry of `ml/prices.json`, such as `cloudflare/standard-4`. Set by the Cloudflare Worker. Unset: the cost is not known, and nobody is asked |

## Live updates

`GET /api/events` is a Server-Sent Events stream of the user's library:

```
retry: 3000

id: 41
event: hello
data: {"seq":41}

id: 42
event: change
data: {"seq":42,"entity":"asset","id":"0194...","op":"upsert"}

: ping
```

- The change triggers `NOTIFY openphotos_library` with `{library, seq, entity, id, op}`. Each API
  process holds one `LISTEN` connection (opened with its first stream) and hands each notification
  to the streams of that library.
- **When the LISTEN connection is lost** (a database restart, a dropped network) the hub reconnects
  with exponential backoff (1 s, doubling to 30 s, with jitter). A connection that dies without a
  sign is found by testing it (`SELECT 1`) after 30 s of silence, and TCP keepalives are on.
  Once it is listening again, every open stream replays what it missed from `library_changes`
  (or gets `reset` if that is more than 500 records) and a `shared-reset`, so nothing is lost
  silently.
- **Shutdown.** An open stream never ends by itself and uvicorn waits for open connections before
  it runs the lifespan shutdown, so the API runs a `GracefulServer`: when shutdown starts,
  `ChangeHub.close()` ends every stream (its response finishes normally; clients reconnect to the
  next process), and `timeout_graceful_shutdown` of 5 s is the backstop.
- `id` is the library's sequence number. A reconnecting `EventSource` sends `Last-Event-ID`; the
  stream then replays the change records after it from `library_changes` (`?since=` does the same
  on a first connection). More than 500 records to replay become one `reset` event: sync with
  `GET /api/changes` from your own token. An unknown or future id starts with `hello`.
- Notifications arrive in commit order and the numbers are dense, so a stream that sees a gap (its
  LISTEN connection dropped, or it fell 1000 events behind) reads what it missed from the table.
- A comment line every `OPENPHOTOS_EVENTS_HEARTBEAT_SECONDS` (default 15) keeps proxies from
  closing an idle stream. Events carry ids and kinds only, never file names; the client fetches
  rows with `GET /api/changes`.
- Every writer of those tables produces events: upload completion (asset created), the metadata,
  thumb and video stages (dates, thumbnail ready, video playable), favorites, trash and albums.

**Proxies must not buffer the stream.** The response sets `Cache-Control: no-cache, no-transform`
and `X-Accel-Buffering: no` (nginx honours it). Vite's dev and preview proxies pass it through.
Caddy flushes `text/event-stream` responses immediately; a compression layer in front must skip
that type. The production proxy (OP-021) should keep `/api/events` out of any response buffering and
allow long-lived connections (no short read timeout).

**The feed follows what an album shows (migration 0017).** An asset row carries `variants`, the
version (stored object id) of each derivative, and a thumbnail made again replaces the object
without touching the asset row; `stored_objects` therefore has the same deferred change triggers as
`asset_videos`, and recording an asset also records every album that holds it (or the other file
of its RAW+JPEG pair), in the album's own library, so a contributor's change reaches the owner's
feed. Only changes an album can show do this: trash or restore, the sort time, the pair, the
preview status, the video proxy and the objects. A favorite does not touch albums.

When the stream cannot be opened, the web client polls `GET /api/changes` instead (root README,
"Library on a server").

## Live updates (shared albums)

Streams of signed-in users also carry `album` events for the albums shared with them, without an
`id` (`Last-Event-ID` stays the user's own library number):

```
event: album
data: {"album":"0194...","entity":"asset","id":"0194...","op":"upsert"}
```

- `entity` is `share` (the user's share was created or changed, `upsert`, or ended, `delete`),
  `album` (renamed, cover changed, deleted), or `asset` (added, removed, changed, trashed).
- Refetch the album with `GET /api/albums/{id}` and `GET /api/assets?album=`.
- The owner's streams get the `share` events of their albums, and `asset` events for
  contributors' assets (those live in another library, so the library feed does not carry them).
- Deferred constraint triggers (migration 0016) `NOTIFY openphotos_album` at commit time. They
  fire only for albums with an active share.
- When nothing but a photo's location changed, only the people who may know that location get the
  event ("Location in shared albums"): the notification names them, and the hub sends it to
  their streams alone.
- The hub keeps, per stream, the set of shared albums it follows. It loads the set when the
  stream opens and changes it on `share` notifications, before routing anything after them. A
  revoke therefore stops the stream's album events at once.
- If a stream falls behind or the LISTEN connection drops, the stream gets `shared-reset`
  (`data: {}`). The client then refetches `GET /api/shared-albums` and the albums it shows.

## Places

Place names (OP-025, OP-046): which country, region and city each photo was taken in, worked out on this
server from its GPS position. No request ever goes to a geocoding service. Code: `places/gazetteer.py` (the
lookup and search), `library/place_assign.py` and `jobs/places.py` (the `place` stage),
`library/places.py` and `api/places.py` (the API).

### The gazetteer

`server/assets/places/` goes into the image at `/usr/share/openphotos/places` (`OPENPHOTOS_PLACES_DIR`):

| File | What | Size |
|---|---|---|
| `places.bin` | 246 countries, 3 791 regions, 227 664 cities, 10 124 sections of cities, with search names | 24.6 MB (12.3 MB compressed) |
| `places.json` | SHA-256, size, counts, attribution, licence and sources | |

The data is [GeoNames](https://www.geonames.org/) (CC BY 4.0): `cities500` (places with 500 people or more),
the first-level divisions and the countries, from the dump of 2026-12-20. `scripts/build_gazetteer.py` makes
the file. GeoNames replaces its dumps daily, so the script pins the Internet Archive's copies by timestamp and
SHA-256, and refuses anything else. The file is committed, and a test checks it against `places.json`.

`cities500` rather than the smaller `cities15000`: with only larger towns, a village photo gets the name of a
town 20 km away. It costs memory hardly anything, because the file is mapped, not loaded. It is not in Postgres
either: 240 000 rows and their names would take over 100 MB of a small database, and a name index with accents
folded would need extensions. The lookup reads a few kilobytes of the mapping and takes about 0.1 to 0.3 ms;
a search reads through the 10 MB of names in tens of milliseconds. The kernel shares those pages between the
processes of a container and drops them when memory is short.

### From a position to a place

* The nearest place within 30 km gives the city. Among those within 2 km in the same region, the most populous
  wins. A section of a city (Shibuya, Spandau) is a point of its city, which gives a large city its real shape.
* From 30 to 100 km there is no city. The region and the country are given only if every place about as near
  agrees on them: a boat off Goa is in "India", one in the English Channel nowhere, Yellowstone in "United States".
* Farther than that, nothing: open sea, ice sheets, and the (0, 0) some cameras write without a fix.

Limits: the country is that of the nearest place, not a surveyed border, so a photo within a few kilometres of
a border can get the town on the other side (Windsor's waterfront is nearest to Detroit). Some countries'
sections are missing in GeoNames, so parts of a city can get the name of a town beside it (LHR is in Stanwell).

### The `place` stage

`metadata` queues `place` for every file with a position. It sets `assets.place_id` (the most specific
place) and `assets.place_version` (the rules and data that were asked), and adds the place, its region and
its country to `places`. A RAW+JPEG pair gets one place, that of the JPEG's position. A file without a
position has none, whatever its partner has.

`place-backfill` runs every 10 minutes per library, at backfill priority, for photos with a position whose
`place_version` is not the current one: photos from before this feature, and all of them after new data or
rules (`RULES`, `DATASET` in `gazetteer.py`). A run handles up to 10 000 photos in transactions of 250 and
skips rows that something else has locked, so uploads do not wait for it.

**Changing a position** (OP-047): a trigger clears the place whenever `gps_lat` or `gps_lon` changes, so an old
name never stays. Write the position, flush, then call `place_assign.assign_places(db, gazetteer, ids)` in the
same transaction to answer with the new place; or leave it to `queue_place` or the backfill.

### Places API

All routes need a signed-in user and finished key setup; writes need `X-OpenPhotos-CSRF: 1`. **Ids are
strings:** a GeoNames number, or the UUID of a personal place. They are what the filter field `placeIds` takes.
Dates are wall-clock times (`YYYY-MM-DDTHH:MM:SS`). `cover` is `{assetId, thumb}`, as for albums.

| Route | Answer |
|---|---|
| `GET /api/places?sort=count\|name\|recent` | `{countries, personal, noLocation, unnamed, attribution, syncToken}`. A country has `regions` (each with `cities`) and `cities` (those in no region). Every entry: `{id, kind, name, customName, count, firstTakenAt, lastTakenAt, cover}`; countries also `countryCode`. A region or country counts everything in it |
| `GET /api/places/{id}` | `{place, count, firstTakenAt, lastTakenAt, cover, bounds, visits, visitCount, nearby, children, attribution, syncToken}`. A visit is photos with no gap over 7 days: `{firstTakenAt, lastTakenAt, count, cover}`, newest first, at most 100. `nearby`: up to 6 other cities with photos within 50 km, with `distanceKm`. `children`: what is directly in a country or region. `bounds` follows the `bbox` rule (`west` above `east` crosses the antimeridian). 404 for an unknown id |
| `GET /api/places/search?q=&limit=` | `{results, attribution}`: any place of the gazetteer, photos or not. Any case, with or without accents, in many languages; the user's own names first, then exact names, then by population. `paris, texas` narrows by region or country. `limit` 1 to 50, default 10. 503 `places_unavailable` if the installation has no gazetteer |
| `PUT /api/places/{id}/name` `{name}`, `DELETE` | The user's own name for a place (`customName` everywhere), or back to the original. Answers the place |
| `GET`, `POST /api/places/personal`, `PATCH`, `DELETE /api/places/personal/{uuid}` | Personal places: `{name, lat, lon, radiusM}` (25 to 50 000 m, default 200). Every photo within the radius is in it. 409 `too_many_places` after 50 |

A place in these answers is `{id, kind, name, customName, countryCode, region, country, lat, lon, radiusM}`,
where `kind` is `country`, `region`, `city` or `personal`, and `region` and `country` are `{id, name,
customName}` or null. `GET /api/assets/{id}` has the same as `place` (null without one) and
`personalPlaces: [{id, name}]`.

**Attribution.** Show `attribution` (`{text, url, license, licenseUrl}`, "Place names from GeoNames") where
place names are listed.

**Access.** The routes above are about the user's own photos: another person's photo in a shared album is in no
list, count, visit or nearby place, with any setting. In the album itself, the place filter, the facet and the
detail's `place` treat such a photo as one without a location, whether or not it has one, unless its owner
included locations ("Location in shared albums"); so for the album's owner and a contributor's photos too. The
`places` table is shared by all users of the server and shows where somebody has photos, so names are answered
from the gazetteer, and from that table only for the place of a photo whose location the user may know. Own
names and personal places are never shown to anyone else, also when locations are included. An unknown personal place in a filter matches nothing, the same as someone else's.

**Measured** on CI, `tests/library/test_places_api.py::test_a_100k_library` (80 000 of 100 000 photos in 500
cities; the figures are in the log's warnings, "TimingReport: 100k places"). On a slow run (one where
`POST /api/facets` without places took 440 ms): backfill 2 900 photos a second; p95 of `GET /api/places` 198 ms,
a country 184 ms, a city 125 ms, search 25 ms; facets with places 455 ms; the timeline index of one country 126 ms
and of one city 15 ms.

### Setting

`OPENPHOTOS_PLACES_DIR` (default: `server/assets/places` in a checkout, `/usr/share/openphotos/places` in the
image).

## Maps

Self-hosted map tiles (OP-044). The browser never contacts a tile host: tiles, style and glyphs come
from this server, and the CSP keeps `connect-src 'self'`. Everything needs a signed-in user (owner
decision Q20); nothing is public.

### What ships

`server/assets/maps/` goes into the image at `/usr/share/openphotos/maps` (`OPENPHOTOS_MAPS_DIR`):

| File | What | Size |
|---|---|---|
| `world.pmtiles` | Zoom 0-5 vector tiles of the whole world (land, water, borders, place names) | 15.1 MB |
| `world.json` | SHA-256, size, zoom range, attribution, licence and source of the archive | |
| `fonts/` | Noto Sans Regular and Medium glyphs (Latin, Greek, Cyrillic, Latin Extended Additional, punctuation) | 1.4 MB |

Source: a [Protomaps](https://protomaps.com/) basemap build of 2026-12-21 (schema 4.15.2), whose data is
(c) OpenStreetMap contributors under the ODbL, with Natural Earth (public domain). The archive is a
byte-for-byte subset of the build's tiles (`scripts/build_world_basemap.py --max-zoom 5`). It is committed
with its checksum instead of being downloaded during the image build, because the build host keeps only the
latest few daily builds, so a pinned URL would stop working. A test checks the file against `world.json`;
the notices are in `THIRD_PARTY_NOTICES.md`. Zoom 0-5 is 15 MB; zoom 0-6 would be 45 MB. Past zoom 5
MapLibre overzooms the tiles, and an extract (below) adds real detail. Glyphs cover the scripts above; names
in other scripts draw without those characters, and the style prefers `name:en`.

The attribution ((c) OpenStreetMap contributors, link, licence `ODbL-1.0`) is in `world.json`, in the
`attribution` field of `GET /api/maps`, and in each source of the style, so MapLibre's attribution control
shows it.

### Extracts in the bucket

```
openphotos maps add <url|file> [--name LABEL] [--attribution TEXT] [--no-activate]
openphotos maps list
openphotos maps use NAME|world
openphotos maps remove NAME
```

`add` takes a path or an `http(s)` URL (streamed, nothing is written to local disk). The header is checked
before the upload starts; after it, the root directory and metadata are read back from the bucket with
ranged reads, and an object that fails is deleted. Only vector (MVT) PMTiles v3 archives with gzip or no
directory compression are accepted. The object is stored as `maps/<label>-<8 hex>.pmtiles` (a name is never
reused for other bytes, so it can be cached forever) and listed in `maps/manifest.json`. The new archive
becomes the active one unless `--no-activate`. Attribution is the file's own, reduced to plain text (markup
in a downloaded file is never passed on), or `--attribution`.

**Not encrypted, on purpose.** The no-plaintext rule protects what users put into the library. A map extract
is public OpenStreetMap data, identical for everyone, with nothing about the library in it. Plain objects keep
ranged reads cheap (a pan is dozens of small reads), work without keys and can be inspected with
`pmtiles show`. The bucket provider can see which areas the owner added. The manifest is plain JSON for the
same reason.

The active extract is drawn over the bundled world map with the same layers, so outside the extract the map
falls back to the world archive. Only one extract is active at a time. The manifest is read-modify-written
without a lock: run one `maps` command at a time.

### Endpoints

| Route | Who | |
|---|---|---|
| `GET /api/maps` | signed in | `styleUrl`, `attribution`, `world` and the active `extract` (name, url, zoom range, bounds, size, attribution) |
| `GET /api/maps/style.json[?lang=de&theme=dark]` | signed in | MapLibre style; every URL is absolute on the origin of the request |
| `GET`, `HEAD /api/maps/{name}.pmtiles` | signed in | byte ranges of one archive |
| `GET /api/maps/fonts/{fontstack}/{range}.pbf` | signed in | glyphs; a range that is not shipped is an empty glyph set |
| `GET /api/admin/maps` | owner | bundled and bucket archives (sha256, source, added), and the active one |
| `PUT /api/admin/maps/active` | owner | `{"name": "<archive>"}` or `{"name": null}`; audited as `maps.activate` |

**Range proxy, not a tile endpoint.** The PMTiles reader in the browser walks the directory itself with a few
ranged reads and caches them; the server stays a byte server that treats a file on disk and a bucket object
alike (`ObjectStore.get` with a `ByteRange`) and needs no tile or Hilbert-curve code. It works for any valid
archive. A `/tiles/{z}/{x}/{y}` endpoint would be a second implementation of the format on the hot path.

Range rules (shared with media delivery): one range gives `206` and `Content-Range`; a suffix range
(`bytes=-N`) works; a range past the end gives `416` with `Content-Range: bytes */size`; several ranges,
another unit or a malformed header are ignored (`200`, whole file); `If-Range` with another version gives the
whole file. Archive responses are `private, max-age=31536000, immutable` with the strong ETag `"<name>"`;
`If-None-Match` gives `304`. The style and the archive list use `private, no-cache`. There is no server-side
range cache: the browser caches ranges and archives are immutable, so a cache here would add little.

If the bucket cannot be read, the bundled map keeps working; a listed archive whose object is gone answers
`502 map_missing`.

### Settings

`OPENPHOTOS_MAPS_DIR` (default: `server/assets/maps` in a checkout, `/usr/share/openphotos/maps` in the image).

### For the client (OP-045)

Register the `pmtiles` protocol, fetch `/api/maps/style.json` (pass `lang` for the UI language) and show the
`attribution` of the style's sources. MapLibre must use a self-hosted worker (see
`docs/design/security.md`, "Map tiles and the CSP"). No sprite is referenced.
The web client's map (`src/map/`) finds its photos with `POST /api/assets/query` (`hasLocation` and `bbox`)
and places them by the rows' `location`.

## Faces: the engine

`openphotos/ml/faces_*.py` turns a picture into faces and faces into people. It takes arrays and an
onnxruntime session and knows no database, bucket or model file, so the tests need no download.
The rules are in `docs/design/search-and-people.md`, section 5. Import these modules inside the job
that uses them, not at the top of a module every process loads.

| Module | What |
|---|---|
| `faces_detect.py` | YuNet: input, outputs, overlapping boxes, which faces are kept |
| `faces_embed.py` | Alignment and SFace, quality, the face picture; `look_at` does it all for one picture |
| `faces_link.py` | Average linkage in the memory of the vectors: no table of all pairs, no scikit-learn |
| `faces_people.py` | `PeopleIndex` (gives a face to a person, suggestions) and `new_groups` (the pool) |

* Two groups of faces are joined while the **mean** similarity of all pairs between them is high
  enough. HDBSCAN, which the product plan named, and any rule that looks at the nearest face only,
  can join two people through a few faces that look like both.
* The groups do not depend on the order of the faces. Giving faces to people one at a time does, a
  little, for close calls: a person's looks change with every face they get.
* `Rules` and `DetectRules` hold every threshold; the values in use are in the manifest. They were
  measured with the real models: `tests/ml/test_real_faces.py` runs in the CI job "ML models" only,
  fetches public-domain portraits, prints the numbers and compares ours with OpenCV's.
