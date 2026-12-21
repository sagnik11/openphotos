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
         ffmpeg, LibRaw; always on, cron keeps it up)
                         │
                         └──► bucket: R2 / S3 / GCS over HTTPS (user's choice)
Cron Trigger Worker ── wakes the worker container, runs periodic sweeps
Secrets: master key, DB URL, auth secret ── Worker secrets → container env
```

| Concern | VPS (Compose) today | Cloudflare |
|---|---|---|
| TLS, routing, headers | Caddy (`deploy/Caddyfile`) | Edge Worker. The same headers and CSP, ported, plus a test that compares the two |
| Static web app | Caddy serves `/srv` | Workers Static Assets |
| Auth | `auth` container | `auth` container. It may move to a Worker later (Hono runs on Workers) |
| API | `api` container | `api` container. Requests reach it through a Durable Object |
| Jobs | `worker` container | `worker` container, always on. A Cron Trigger restarts it if it stops |
| Database | Postgres container | PlanetScale Postgres created from the Cloudflare dashboard, billed by Cloudflare |
| Master key | `./keys/master.key` file | Worker secret `OPENPHOTOS_MASTER_KEY`, passed to the containers as an environment variable |
| Bucket | Wizard: S3, GCS, R2, SeaweedFS | Wizard: R2 (default), S3, GCS |
| Ciphertext cache | Docker volume | Container ephemeral disk. Lost on restart, which is fine for a cache |
| Backups | `openphotos backup` (pg_dump to the bucket) | PlanetScale's own backups, plus `openphotos backup` from the worker container |
| Email | SMTP | SMTP. Cloudflare's email sending may come later |

## 2. Why these choices

- **Postgres through PlanetScale, not D1.** The data layer depends on Postgres features: deferred triggers for the change feed, `LISTEN/NOTIFY` for live updates and job wake-ups, `SKIP LOCKED` for the job queue, and pgvector later for search. Moving to D1 (SQLite) would mean rewriting all of it. PlanetScale Postgres can be created from the Cloudflare dashboard and billed to the Cloudflare account.
- **Containers connect to Postgres directly, not through Hyperdrive.** Hyperdrive pools connections in transaction mode and does not support `LISTEN/NOTIFY`. Cloudflare's outbound-traffic docs say that with `enableInternet: true`, connections other than intercepted HTTP "reach the Internet directly, including connections on other ports". **Verify** a long-lived LISTEN connection in the first deploy test (section 5).
- **Request bodies.** Uploads are sent in 8 MiB parts, well under the 100 MB per-request limit on Free and Pro plans. Responses (downloads, ZIPs, video) stream with no size limit.
- **Live updates.** Server-Sent Events go through Worker → Durable Object → container. If long-lived streams are cut, the client already falls back to polling `/api/changes` every 15 s, so nothing is lost. **Verify** how long streams stay open.

## 3. Trust model change

On a VPS with R2, Cloudflare stores only ciphertext and never holds the key. Here, **Cloudflare runs the code that decrypts photos and holds the master key as a secret**, so Cloudflare could technically read every library. The owner accepted this (Q21). Encryption at rest still protects the bucket from anyone holding only the bucket, including a bring-your-own bucket at another provider. [security.md](./security.md) records this as an operator choice.

## 4. Master key on Cloudflare

Containers have no persistent disk, and the app cannot write Worker secrets (that would need a Cloudflare API token inside the app). So on Cloudflare the key is created **before** deploy, not by the setup wizard:

1. Run `openphotos keys init` (from the server image, locally or in CI). It prints the recovery kit once, and that kit is the key.
2. Save the kit as the Worker secret `OPENPHOTOS_MASTER_KEY` with `wrangler secret put`.
3. The setup wizard detects that the key is already set ("external key mode"). It skips key creation and the key-file steps, and asks the owner to confirm two groups of the kit they saved.

Rotating the key on Cloudflare means a new secret plus a re-key job, which comes with OP-067.

## 5. Unknowns to verify on the first real deploy

These can't be tested in CI without a Cloudflare account. The deploy workflow runs a post-deploy smoke test that checks them:

1. The api and worker containers keep a direct TLS connection to PlanetScale, and `LISTEN` receives `NOTIFY`.
2. An SSE stream through the Worker stays open longer than 5 minutes with heartbeats.
3. The worker container stays running, and the Cron Trigger restarts it after a forced stop.
4. A large original (more than 1 GiB, many parts) uploads and downloads byte for byte.
5. Container image architecture and size fit the limits. Images are currently 1 to 2 GB, under the 8–20 GB disk per instance.

## 6. Work plan

| ID | Work | Notes |
|---|---|---|
| CF-1 | Edge Worker: static assets, routing to containers, security headers and CSP ported from the Caddyfile, client IP, size limits. `wrangler.jsonc` with container classes for auth, api and worker, and a Cron Trigger | A parity test checks that the Worker and Caddy send the same headers |
| CF-2 | External key mode, `openphotos keys init`, Postgres over TLS with PlanetScale settings (`sslmode=require`, connection limits), migrations as a deploy step | Server and auth changes |
| CF-3 | Deploy workflow: build images, run migrations, `wrangler deploy`, post-deploy smoke test (section 5). Gated on the owner's `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID` secrets | No secrets, no deploy. CI still tests everything with Compose |
| CF-4 | Docs: `docs/deploy-cloudflare.md` rewritten around Cloudflare-native, with the VPS options moved to self-hosting.md | |
| CF-5 (later) | Auth as a Worker (Hono plus Hyperdrive); map tiles served straight from R2 by the Worker; Cloudflare email sending | Optional |

## 7. What the owner sets up (once)

- A Cloudflare account on the **Workers Paid** plan, which Containers require.
- **PlanetScale Postgres** from the Cloudflare dashboard (Storage & databases → Postgres & MySQL → Create PlanetScale database), with its connection string.
- An **R2 bucket** and an R2 API token (or another bucket).
- A scoped **Cloudflare API token** for deploys, plus the account ID, added by the owner as GitHub repository secrets.
- The master key, created with `openphotos keys init` and saved as a Worker secret.

## Sources

- Containers outbound traffic: https://developers.cloudflare.com/containers/configuration/outbound-traffic/
- Containers to Workers bindings: https://developers.cloudflare.com/containers/configuration/workers-connections/
- Containers limits: https://developers.cloudflare.com/containers/platform-details/limits/
- Containers GA: https://developers.cloudflare.com/changelog/post/2026-04-13-containers-sandbox-ga/
- Hyperdrive unsupported features (LISTEN/NOTIFY): https://developers.cloudflare.com/hyperdrive/reference/supported-databases-and-features/
- PlanetScale billed through Cloudflare: https://developers.cloudflare.com/changelog/post/2026-06-18-planetscale-databases-cloudflare-billing/
