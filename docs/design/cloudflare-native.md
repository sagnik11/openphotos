# Cloudflare-native deployment

Status: **accepted** (owner decision [Q21](../product-plan/11-decisions.md), 2026-12-22). This document is the plan for running all of OpenPhotos on Cloudflare: Workers, Containers, and Postgres billed through Cloudflare. Docker Compose stays as the local development and CI stack, and it is built from the same images.

The only thing users choose is **the bucket**: R2 (the default), S3, Google Cloud Storage, or any S3-compatible store.

## 1. Target architecture

```
Browser
  │ HTTPS (Cloudflare edge)
  ▼
Edge Worker  ── static web app (Workers Static Assets)
  │  security headers, CSP, request size limits, client IP from CF-Connecting-IP
  │  routes /api/auth/* and /api/* to container instances (Durable Object → container)
  ├──► auth container   (Node, Better Auth)        ─┐
  ├──► api container    (Python FastAPI)            ├─► PlanetScale Postgres (billed via Cloudflare)
  └──► worker container (Python jobs: libvips,      ─┘    direct TLS connection, port 5432
         ffmpeg, LibRaw; runs while there is work)
                         │
                         └──► bucket: R2 / S3 / GCS over HTTPS (user's choice)
Cron Trigger ── reads the job queue, starts the worker container when something is due
Secrets: master key, DB URL, auth secret ── Worker secrets → container env
```

| Concern | VPS (Compose) today | Cloudflare |
|---|---|---|
| TLS, routing, headers | Caddy (`deploy/Caddyfile`) | Edge Worker. The same headers and CSP, ported, plus a test that compares the two |
| Static web app | Caddy serves `/srv` | Workers Static Assets |
| Auth | `auth` container | `auth` container. It may move to a Worker later (Hono runs on Workers) |
| API | `api` container | `api` container. Requests reach it through a Durable Object |
| Jobs | `worker` container | `worker` container, started when there is work and stopped when idle (section 4.4) |
| Database | Postgres container | PlanetScale Postgres created from the Cloudflare dashboard, billed by Cloudflare |
| Master key | `./keys/master.key` file | Worker secret `OPENPHOTOS_MASTER_KEY`, passed to the containers as an environment variable |
| Bucket | Wizard: S3, GCS, R2, SeaweedFS | Wizard: R2 (default), S3, GCS |
| Ciphertext cache | Docker volume | Container ephemeral disk. Lost on restart, which is fine for a cache |
| Backups | Daily `pg_dump` to the bucket, by the worker | The same: a daily encrypted copy in the bucket, made by the worker. PlanetScale's own backups besides |
| Email | SMTP | SMTP. Cloudflare's email sending may come later |

## 2. Why these choices

- **Postgres through PlanetScale, not D1.** The data layer depends on Postgres features: deferred triggers for the change feed, `LISTEN/NOTIFY` for live updates and job wake-ups, `SKIP LOCKED` for the job queue, and pgvector later for search. Moving to D1 (SQLite) would mean rewriting all of it. PlanetScale Postgres can be created from the Cloudflare dashboard and billed to the Cloudflare account.
- **Containers connect to Postgres directly, not through Hyperdrive.** Hyperdrive pools connections in transaction mode and does not support `LISTEN/NOTIFY`. Cloudflare's outbound-traffic docs say that with `enableInternet: true`, connections other than intercepted HTTP "reach the Internet directly, including connections on other ports". **Verify** a long-lived LISTEN connection in the first deploy test (section 5).
- **Request bodies.** Uploads are sent in 8 MiB parts, well under the 100 MB per-request limit on Free and Pro plans. Responses (downloads, ZIPs, video) stream with no size limit.
- **Live updates.** Server-Sent Events go through Worker → Durable Object → container. If long-lived streams are cut, the client already falls back to polling `/api/changes` every 15 s, so nothing is lost. **Verify** how long streams stay open.

## 3. Trust model change

On a VPS with R2, Cloudflare stores only ciphertext and never holds the key. Here, **Cloudflare runs the code that decrypts photos and holds the master key as a secret**, so Cloudflare could technically read every library. The owner accepted this (Q21). Encryption at rest still protects the bucket from anyone holding only the bucket, including a bring-your-own bucket at another provider. [security.md](./security.md) records this as an operator choice.

## 4. Server contract on Cloudflare (CF-2)

What the server and auth images expect from the platform. Implemented in CF-2; checked in CI by the deploy smoke test's `external-key` variant (`scripts/deploy_smoke.py --external-key` with the overlay `scripts/compose.external-key.yml`), which runs the stack with `OPENPHOTOS_MASTER_KEY`, no keys volume, scratch on disk and Postgres over `verify-full` TLS.

### 4.1 Master key (external key mode)

Containers have no persistent disk, and the app cannot write Worker secrets (that would need a Cloudflare API token inside the app). So on Cloudflare the key is created **before** deploy, not by the setup wizard:

1. `docker run --rm --network none openphotos-server:<tag> openphotos keys init`. It needs no database, bucket or network. It prints to stdout, once: the key id, the recovery kit (the kit is the key) with its 12 groups numbered, a warning, and as the last line `OPENPHOTOS_MASTER_KEY=<value>`.
2. Save the value as the Worker secret `OPENPHOTOS_MASTER_KEY` (`wrangler secret put OPENPHOTOS_MASTER_KEY`) and pass it to **both** the api and the worker containers. Keep the kit offline.
3. Optional: `openphotos keys check` (reads `OPENPHOTOS_MASTER_KEY`) or `... keys init | openphotos keys check --stdin` validates a value and prints only its key id. Exit code 0 when valid, 2 when not; the value is never printed.

| | |
|---|---|
| Variable | `OPENPHOTOS_MASTER_KEY` |
| Value | The recovery kit string: `OPK1-` and 12 groups of 5 Base32 characters (`A`-`Z`, `2`-`7`), for example `OPK1-ABCDE-...` (76 characters). Case, spaces and hyphens are ignored |
| Integrity | A version byte and a 32-bit SHA-256 checksum inside the kit, and canonical Base32. A wrong, truncated or garbled value is refused at start (`master_key_damaged`, API in key-error mode, worker exit code 3); it is never used |
| With `OPENPHOTOS_MASTER_KEY_FILE` | Setting both is a startup error: api and worker log `master_key_conflict` and exit with code 3 before serving. An empty variable counts as unset |

The setup wizard sees `keySource: "environment"` in `GET /api/admin/keys` ("external key mode"). It does not create, show or download a kit, and writes no file. It shows that the key is managed outside OpenPhotos, with its key id to compare with what `keys init` printed, then `POST /api/admin/keys/setup` registers the configured key (201, `kit: null`, `keyFile: null`, `external: true`). The owner then confirms two groups of the kit they saved, as on a VPS. The key-directory read-only advice and the disk-encryption acknowledgement do not apply (`diskEncryptionAckRequired: false`).

**Rotating it** ([encryption.md, section 5.4](./encryption.md#54-master-key-rotation)): the owner adds the new kit as a second secret, `OPENPHOTOS_MASTER_KEY_NEXT`, which only the api and the worker get. Without it `POST /api/admin/keys/rotation` answers **409 `master_key_external`** (as does `openphotos keys restore-file`: there is no file). It is ignored until the owner starts a rotation, and a damaged one does not stop the server. A process that has both uses the one the database names. A different main secret on its own (another `keys init`) is refused as `master_key_mismatch`, never adopted.

A changed secret reaches a container only when it starts again. The Worker compares a digest of the container's settings and restarts the api at the next request and the worker at the next cron run, within about two minutes. `GET /api/admin/keys` reports in `externalKeys` which key ids the api and the worker were started with, and the last step of a rotation is refused until both have the new key alone.

The auth service never reads the master key.

### 4.2 Postgres (PlanetScale)

| | |
|---|---|
| Variable | `OPENPHOTOS_DATABASE_URL`, the same value for migrations, api, worker and auth |
| Form | `postgresql+psycopg://USER:PASSWORD@HOST:5432/DATABASE?sslmode=verify-full` (auth also accepts `postgresql://`) |
| Port | **5432, the direct port.** Not PgBouncer's 6432: api and worker keep LISTEN connections (`openphotos_jobs`, `openphotos_keys` in the worker; `openphotos_library`, `openphotos_album` in the api), and transaction pooling cannot carry them. On 6432 (or `pgbouncer=true`) both log a warning and fall back to polling: the worker polls the queue every 5 s and re-checks keys every 30 s; the web client reads `/api/changes` |
| TLS | `sslmode=verify-full` checks the chain and the host name against the system CA bundle. Python: the image sets `SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt` (from `ca-certificates`), and a verifying URL without `sslrootcert` gets that bundle (libpq would otherwise look for `~/.postgresql/root.crt`); this covers the engines, LISTEN connections, Alembic and `pg_dump`. Node: Node's bundled roots (plus `NODE_EXTRA_CA_CERTS`). `sslmode=require` encrypts without verifying; `sslrootcert=<file>` names a private CA. Auth refuses `prefer` and `allow` |
| LISTEN | One dedicated connection per process, outside the pool: `connect_timeout=10`, TCP keepalives (30 s idle, 10 s interval, 3 probes), `SELECT 1` after 30 s of quiet, reconnect with exponential backoff (1 s doubling to 60 s, ±25 % jitter). After a reconnect the worker re-checks keys and the queue; the api replays missed changes to open streams |

Pools are per process and conservative, to stay under PlanetScale's connection limits:

| Variable | Default | Process |
|---|---|---|
| `OPENPHOTOS_DB_POOL_SIZE` | `5`; worker: its job slots + 2 | api, worker, CLI |
| `OPENPHOTOS_DB_MAX_OVERFLOW` | `5` | api, worker, CLI |
| `OPENPHOTOS_DB_POOL_TIMEOUT_SECONDS` | `30` | api, worker, CLI |
| `OPENPHOTOS_DB_POOL_RECYCLE_SECONDS` | `1800` (connections are also pinged before use) | api, worker, CLI |
| `OPENPHOTOS_AUTH_DB_POOL_MAX` | `5` | auth |

Peak per instance: api 5 + 5 + 1 LISTEN, worker (2 slots) 4 + 5 + 1 LISTEN, auth 5.

**No superuser.** Migrations run as the database's owner role (a normal role, `NOSUPERUSER`); they use plpgsql triggers, constraint triggers and advisory locks, and create **no extension**, so PlanetScale needs none enabled today. pgvector (`vector`) will be needed when semantic search lands; it will come with its own migration. CI migrates a fresh database as a `NOSUPERUSER` owner role (`tests/test_cloudflare_ready.py`).

**Migrations** are a deploy step before the containers roll: `alembic upgrade head` in the server image, for example

```
docker run --rm -e OPENPHOTOS_DATABASE_URL='postgresql+psycopg://...:5432/...?sslmode=verify-full' openphotos-server:<tag> alembic upgrade head
```

It takes a Postgres advisory lock, so concurrent runs are serialized, and it is a no-op when up to date.

### 4.3 Containers: ports, health, disk

| Container | Command | Listens on | Health |
|---|---|---|---|
| api | `api` (image default) | `0.0.0.0:8080` (`OPENPHOTOS_HOST`, `OPENPHOTOS_PORT`) | `GET /api/health`: 200, or 503 in key-error mode |
| auth | image default | `0.0.0.0:8081` (`OPENPHOTOS_AUTH_HOST`, `OPENPHOTOS_AUTH_PORT`) | `GET /api/auth/health` |
| worker | `worker` | nothing, unless `OPENPHOTOS_WORKER_HEALTH_PORT` is set: then `0.0.0.0:<port>` (`OPENPHOTOS_WORKER_HEALTH_HOST`) | `GET /healthz` (and `HEAD`) |

Worker `/healthz` answers from the moment the process starts, before the database is reached. **200** with JSON when the job loop went round within `max(60, 6 × OPENPHOTOS_WORKER_POLL_SECONDS)` seconds and `SELECT 1` answers (cached 5 s, 3 s timeout); otherwise **503** with the same body. The body: `status` (`ok` or `unavailable`), `phase` (`starting`, `waiting` for the database, `running`, `stopping`), `loop` (`alive`, `stalled`, or the phase), `database` (`ok`, `unreachable`), `keys` (the key status, informational: setup mode is healthy), `listening` (LISTEN connected) and `version`. Other paths 404, other methods 405. A key refusal ends the process with exit code 3 rather than answering 503. Off by default, so Compose is unchanged.

Ephemeral disk, read-only root filesystem except these directories:

| Path | Setting | Notes |
|---|---|---|
| `/tmp` | | Decoder children and libvips spill; needs to be writable |
| `/var/lib/openphotos/scratch` | `OPENPHOTOS_SCRATCH_DIR` (worker) | Decrypted video and heavy originals while a job runs. Created on first use (mode 0700), one directory per job removed when the job ends, leftovers of a crashed worker swept. Exists in the image, owned by uid 10001 |
| `/var/cache/openphotos` | `OPENPHOTOS_CIPHERTEXT_CACHE_DIR` (api, optional) | Ciphertext only. Leave unset to serve every read from the bucket; an unusable directory turns the cache off with a warning |

Nothing else is written, and nothing but Postgres and the bucket has to survive a restart. Map tiles are bundled in the image (`/usr/share/openphotos/maps`).

On a VPS the scratch is a tmpfs (Compose), so decrypted video never reaches a disk. On Cloudflare it is the instance's ephemeral disk: decrypted plaintext touches that disk while a job runs, within the trust model of section 3.

While running jobs have their grace period after a SIGTERM, `phase` is already `stopping`. A second SIGTERM ends the grace period, so the platform looks before it sends one. With `OPENPHOTOS_WORKER_SLEEP=on` the same port answers `POST /sleep`, and the body has `sleepInSeconds` (section 4.4).

### 4.4 The worker sleeps when there is nothing to do

A container is billed for its full memory and disk while it runs. The worker therefore stops when it is idle (`OPENPHOTOS_WORKER_SLEEP`, on by default on Cloudflare, off everywhere else) and is started when there is work. The parts: the worker process decides whether it may stop (`server/src/openphotos/jobs/runner.py`), and its Durable Object starts and stops the container (`WorkerContainer` in `cloudflare/src/containers.ts`).

**Starting.** Three things start it:

1. *A request queued a job that is due now.* The api marks its response with the header `x-openphotos-wake-worker`. The edge removes the header and calls `wake()` on the Durable Object. There is no secret and no endpoint for this: only the edge can call the object, and it looks at the api's responses, not at what a client sends. Handlers commit before they respond, so the job is in the database by then.
2. *The Cron Trigger*, every 2 minutes, reads the queue with one query over a direct TLS connection from the Worker (`cloudflare/src/lookout.ts`): due jobs, delayed retries that fell due, and jobs whose worker is gone (lease expired). It does not ask the api container: any call to that Durable Object renews its idle timeout and would keep it up all day.
3. *The recurring stages.* When the worker stops it says when it has to be up again for them.

**Stopping.** `/healthz` says in `sleepInSeconds` when asking is worth it: `OPENPHOTOS_WORKER_IDLE_MINUTES` after the last job, or a minute after recurring jobs that found nothing. The Durable Object then sends `POST /sleep`. The worker decides under the lock in which it claims jobs: no job runs, no recurring stage is due, and a last look at the queue finds nothing due within 5 minutes and no lease of another worker. If so it claims nothing more, answers 200 with the time of the next start, and exits. Otherwise it answers 409 and carries on. The platform's own inactivity timeout never stops it.

**No gap.** A job committed before the last look is seen by it. A job committed after it comes with a `wake()` that is later still. `wake()` waits until the stop is complete, then starts the container. If the `wake()` is lost, the cron finds the job within 2 minutes. Nothing is claimed after the decision, so no job is interrupted or run twice.

**Resets.** A deploy or a changed secret resets the Durable Object at once, at any point, while the container goes on. What counts is therefore not kept in memory. "Asleep" is written to the object's storage only after the worker agreed, and removed before each start; without it a stopped container counts as crashed and is started. A new object asks a running container whether it is already stopping, and then waits instead of sending a second SIGTERM. An alarm set before each start looks again if the start was cut off.

**Recurring stages** (`jobs/periodic.py`) run together: a sleeping worker is started for them when the first one is due, at least `OPENPHOTOS_WORKER_WAKE_MINUTES` after its last run, and everything that came due in the meantime runs in the same start. They do not count as activity unless they did something (`ctx.did_work()`), so a 10-minute backfill with nothing to fill does not keep the worker up. A new stage needs only its entry in `periodic_stages`; a daily one, such as a database backup, is picked up by the first start after it is due.

**Health.** `GET /api/health/worker` answers `{"status","state","lookout"}`: 200 for `running`, `starting` (for up to three minutes, and only a version that has been healthy before) and `asleep`; 503 for `down`. `asleep` is reported only when the worker agreed to stop, this deployment's image and settings have been up and healthy once, the cron has read the queue in the last 15 minutes, and the next start is not overdue. So each new image or setting is started once to prove itself, and a worker that cannot start fails the smoke test. `lookout` is `failing` when the cron cannot read the queue. The check starts nothing and does not touch the database.

**Places.** `OPENPHOTOS_SERVER_LOCATION` (`cloudflare/src/placement.ts`) moves the containers. A Durable Object never moves, so another place means another object: `main-enam` in the jurisdiction `us`, with the location hint `enam`. The object `main` keeps a record of who holds the service. Before an object starts a container it asks `main`, which first has the last holder stop its container and wait for the end. An object that is refused passes requests on to the holder. After a move the holder keeps the service for at least 5 minutes: while a deploy spreads, old and new versions of the edge both answer and would otherwise move it back and forth. As long as nothing was ever moved there is no record and no extra call between objects.

**Versions.** The health responses carry the edge's version id (`x-openphotos-version`) and that of the Durable Object that answered (`x-openphotos-service-version`). An object serves only after its container was compared with, or started from, the object's own image and settings, and the worker's state is about those too. The smoke test waits until all three match the deployed version.

## 5. Unknowns to verify on the first real deploy

These can't be tested in CI without a Cloudflare account. The deploy workflow runs a post-deploy smoke test that checks them:

1. The api and worker containers keep a direct TLS connection to PlanetScale, and `LISTEN` receives `NOTIFY`.
2. An SSE stream through the Worker stays open longer than 5 minutes with heartbeats.
3. The worker container sleeps when idle and wakes for an upload within seconds, and the Cron Trigger's direct connection to PlanetScale works from the Worker (section 4.4).
4. A large original (more than 1 GiB, many parts) uploads and downloads byte for byte.
5. Container image architecture and size fit the limits. Images are currently 1 to 2 GB, under the 8–20 GB disk per instance.

## 6. Work plan

| ID | Work | Notes |
|---|---|---|
| CF-1 | Edge Worker: static assets, routing to containers, security headers and CSP ported from the Caddyfile, client IP, size limits. `wrangler.jsonc` with container classes for auth, api and worker, and a Cron Trigger | A parity test checks that the Worker and Caddy send the same headers |
| CF-2 | External key mode, `openphotos keys init`, Postgres over TLS with PlanetScale settings (`sslmode=verify-full`, connection limits), migrations as a deploy step, worker health port | Server and auth changes. Done; the contract is section 4 |
| CF-3 | Deploy workflow: build images, run migrations, `wrangler deploy`, post-deploy smoke test (section 5). Gated on the owner's `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID` secrets | No secrets, no deploy. CI still tests everything with Compose |
| CF-4 | Docs: `docs/deploy-cloudflare.md` rewritten around Cloudflare-native, with the VPS options moved to self-hosting.md | |
| CF-5 (later) | Auth as a Worker (Hono plus Hyperdrive); map tiles served straight from R2 by the Worker; Cloudflare email sending | Optional |

## 7. What the owner sets up (once)

- A Cloudflare account on the **Workers Paid** plan, which Containers require.
- **PlanetScale Postgres** from the Cloudflare dashboard (Storage & databases → Postgres & MySQL → Create PlanetScale database), with its connection string.
- An **R2 bucket** and an R2 API token (or another bucket).
- A scoped **Cloudflare API token** for deploys, plus the account ID, added by the owner as GitHub repository secrets.
- The master key, created with `openphotos keys init` and saved as the Worker secret `OPENPHOTOS_MASTER_KEY` (section 4.1), with the printed kit kept offline.

## Sources

- Containers outbound traffic: https://developers.cloudflare.com/containers/configuration/outbound-traffic/
- Containers to Workers bindings: https://developers.cloudflare.com/containers/configuration/workers-connections/
- Containers limits: https://developers.cloudflare.com/containers/platform-details/limits/
- Containers GA: https://developers.cloudflare.com/changelog/post/2026-04-13-containers-sandbox-ga/
- Hyperdrive unsupported features (LISTEN/NOTIFY): https://developers.cloudflare.com/hyperdrive/reference/supported-databases-and-features/
- PlanetScale billed through Cloudflare: https://developers.cloudflare.com/changelog/post/2026-06-18-planetscale-databases-cloudflare-billing/
