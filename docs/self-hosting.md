# Self-hosting OpenPhotos

This guide runs the production stack in [`compose.yml`](../compose.yml) on one Linux host. It
covers installation, HTTPS, first-run setup, secrets and the master key, the bucket, backups and
restore, upgrades, monitoring, your duties as the operator, and troubleshooting. The threat model
is in [docs/design/security.md](./design/security.md).

> [!IMPORTANT]
> OpenPhotos is pre-release software. The encryption design has not been independently reviewed
> yet. Do not put the only copy of your photos in it.

## Contents

1. [What runs where](#1-what-runs-where)
2. [Requirements](#2-requirements)
3. [DNS and HTTPS](#3-dns-and-https)
4. [Install](#4-install)
5. [First run](#5-first-run)
6. [Secrets and the master key](#6-secrets-and-the-master-key)
7. [The bucket](#7-the-bucket)
8. [Backups and restore](#8-backups-and-restore)
9. [Upgrades and migrations](#9-upgrades-and-migrations)
10. [Monitoring](#10-monitoring)
11. [Operator responsibilities](#11-operator-responsibilities)
12. [Hardening reference](#12-hardening-reference)
13. [Troubleshooting](#13-troubleshooting)
14. [Maps](#14-maps)
15. [Deep zoom for large photos](#15-deep-zoom-for-large-photos)

## 1. What runs where

```
internet ──80/443──> proxy   Caddy: TLS, security headers, the web client (static files)
                       │ frontend network (internal)
                       ├──> auth    :8081   /api/auth/*   Better Auth on Node
                       └──> api     :8080   /api/*        FastAPI
                                worker                    job pipeline (thumbnails, metadata, ...)
                                migrate                   one-shot: alembic upgrade head
                                db                        Postgres 16 + pgvector
api, worker ──egress──> your bucket        (or the optional `seaweedfs` service, internal only)
```

* Only `proxy` publishes ports (80, 443 and 443/udp for HTTP/3). `db`, `auth`, `api` and
  `seaweedfs` are on internal Docker networks with no published port and, except for `api` and
  `worker` (which must reach your bucket), no route to the internet.
* One origin: the proxy sends `/api/auth/*` to the auth service, the rest of `/api/*` to the API,
  and everything else to the web client with a fallback to `index.html` for client-side routes.
* Photos are encrypted by the API before they reach the bucket; the keys stay on this host
  ([section 6](#6-secrets-and-the-master-key)).

## 2. Requirements

| | |
|---|---|
| Host | Linux, x86-64 or arm64. 2 cores and 4 GB of memory at least; 4 cores and 8 GB recommended |
| Disk | 20 GB or more for the database, images and logs, **on an encrypted volume** ([section 11](#11-operator-responsibilities)) |
| Software | Docker Engine 24 or later with the Compose plugin 2.24 or later (`docker compose version`), `git`, `openssl` |
| Network | A DNS name pointing at the host, with ports 80 and 443 reachable for certificates (or see [3.2](#32-private-instances-vpn-or-tailnet)) |
| Bucket | S3, Google Cloud Storage or any S3-compatible service (Cloudflare R2, Backblaze B2, MinIO, ...), or the bundled SeaweedFS for an all-in-one install |

The images are built on the host from this repository (`docker compose build`); no registry is
needed. Building takes a few minutes the first time.

## 3. DNS and HTTPS

HTTPS is required: the session cookie is `Secure` with the `__Host-` prefix, and passkeys only
work in a secure context.

Using Cloudflare for DNS (and R2 for the bucket)? Follow
[deploy-cloudflare.md](./deploy-cloudflare.md): keep the record **DNS only** (grey cloud), so
that Caddy terminates TLS on your host and Cloudflare never sees your traffic.

### 3.1 Public DNS (the default)

1. Create an `A` record (and `AAAA` if the host has IPv6) for a host name such as
   `photos.example.com`, pointing at the server.
2. Open ports 80 and 443 (TCP) and 443 (UDP) to the host.
3. Set `OPENPHOTOS_DOMAIN=photos.example.com` in `.env`.

Caddy obtains a certificate from Let's Encrypt (or ZeroSSL) on first start and renews it on its
own. Certificates and the ACME account key live in the `caddy-data` volume. HTTP requests are
redirected to HTTPS.

The proxy sends `Strict-Transport-Security: max-age=63072000; includeSubDomains`. If
`OPENPHOTOS_DOMAIN` is an apex domain that also serves other, HTTP-only sites, remove
`includeSubDomains` from `deploy/Caddyfile` first. `preload` is deliberately not set (see the
comment in the Caddyfile).

### 3.2 Private instances (VPN or tailnet)

A deployment that only your devices can reach over a VPN is the safest option (share links then
work only for people on the VPN). Two ways to get a certificate browsers trust:

* Keep a public DNS name for ACME but publish the ports on the VPN address only
  (`OPENPHOTOS_PUBLISH_HTTP=100.64.0.5:80`, `OPENPHOTOS_PUBLISH_HTTPS=100.64.0.5:443`). This
  works only if the CA can reach port 80 or 443; otherwise use the DNS challenge, which needs a
  Caddy build with your DNS provider's module (not included).
* Use your own certificate: mount it into the proxy and add `tls /path/cert.pem /path/key.pem` to
  the site block in `deploy/Caddyfile`.

`OPENPHOTOS_DOMAIN=localhost` gives a certificate from Caddy's local CA, for trying the stack on
one machine; browsers will not trust it unless you import its root (`docker compose cp
proxy:/data/caddy/pki/authorities/local/root.crt .`).

### 3.3 Another proxy in front

Cloudflare's proxy (orange cloud) and Cloudflare Tunnel are this case, with edge modes built in
(`OPENPHOTOS_EDGE=cloudflare-proxy`, and the overlay `deploy/cloudflare/compose.tunnel.yml`); see
[deploy-cloudflare.md](./deploy-cloudflare.md) for what they change and what Cloudflare then sees.

For another CDN or reverse proxy that terminates TLS in front of Caddy, write an edge file like
those in `deploy/edge/`: its `edge-servers` snippet lists the proxy's addresses
(`trusted_proxies static ...`, `trusted_proxies_strict`) and the header that carries the client
address, and its `edge-upstream` snippet passes the resolved address on
(`header_up X-Forwarded-For {client_ip}`). Mount it into the proxy at
`/etc/caddy/edge/<name>.caddy` and set `OPENPHOTOS_EDGE=<name>`. Otherwise every client appears to
come from that proxy and shares one rate limit. Never trust addresses you do not control: the
client address decides rate limiting and is written to the audit log.

## 4. Install

```sh
git clone https://github.com/sagnik11/openphotos.git
cd openphotos
cp .env.example .env && chmod 600 .env
```

Edit `.env`:

```sh
OPENPHOTOS_DOMAIN=photos.example.com
POSTGRES_PASSWORD=$(openssl rand -hex 32)        # paste the value, hex only
BETTER_AUTH_SECRET=$(openssl rand -base64 32)    # paste the value
OPENPHOTOS_SETUP_TOKEN=$(openssl rand -hex 24)   # optional; otherwise read it from the log
```

Create the key directory, owned by the server's user (uid 10001), on an encrypted disk:

```sh
sudo install -d -o 10001 -g 10001 -m 700 ./keys
```

For the all-in-one bucket only, write the SeaweedFS identity file with your own keys (format in
`.env.example`), readable by SeaweedFS's user (uid 1000) only:

```sh
install -d -m 700 secrets
printf '{"identities":[{"name":"openphotos","credentials":[{"accessKey":"%s","secretKey":"%s"}],"actions":["Admin","Read","Write","List","Tagging"]}]}' \
  "op$(openssl rand -hex 8)" "$(openssl rand -base64 32)" > secrets/seaweedfs-s3.json
sudo chown 1000:1000 secrets/seaweedfs-s3.json && sudo chmod 600 secrets/seaweedfs-s3.json
```

Build and start:

```sh
docker compose up -d --build                 # or: docker compose --profile seaweedfs up -d --build
docker compose ps                            # proxy, auth, api, db healthy; worker running; migrate exited (0)
curl -fsS https://photos.example.com/api/health
```

## 5. First run

The order is fixed by the encryption design: owner account, then keys and the recovery kit, then
the bucket. Until the kit is confirmed, routes that need keys answer `409 setup_incomplete`.

**In the browser.** Open `https://photos.example.com`. A fresh instance sends you to the setup
wizard (`/setup`), which walks through the same steps as below: the setup token (step 1), the
owner account, the recovery kit and its confirmation, and the bucket. Write the kit down when it
is shown; it is shown once. Afterwards, do step 3's disk-encryption acknowledgement and the switch
to a read-only key directory, which the wizard does not cover.

**With curl** (scripted installs, or if the browser flow fails). The commands below use a cookie
jar file and the two headers every state-changing request needs (`X-OpenPhotos-CSRF: 1` and an
`Origin` matching the instance). Run them from any machine; delete `jar.txt` afterwards (it holds
your session).

```sh
H=https://photos.example.com
alias op='curl -fsS -b jar.txt -c jar.txt -H "X-OpenPhotos-CSRF: 1" -H "Origin: $H" -H "Content-Type: application/json"'
```

1. **Setup token.** If `OPENPHOTOS_SETUP_TOKEN` is empty, read the generated one:
   `docker compose logs auth | grep 'Setup token'`. It stops someone who reaches a fresh instance
   before you from claiming it, and stops working once the owner exists.
2. **Owner account** (password: 12 characters or more, not a common one):
   ```sh
   op "$H/api/auth/setup" -d '{"setupToken":"<token>","email":"you@example.com","name":"You","password":"<password>"}'
   op "$H/api/me"
   ```
3. **Keys and recovery kit.** This creates the master key, writes it to `./keys/master.key` and
   returns the recovery kit **once**:
   ```sh
   op -X POST "$H/api/admin/keys/setup" -d '{}'
   ```
   The answer holds `kit` (`OPK1-` and 12 groups of five characters) and `challenge.groups`, two
   group numbers. Write the kit down on paper or store it in a password manager now, then type
   back the two groups asked for:
   ```sh
   op "$H/api/admin/keys/confirm" -d '{"groups":["ABCDE","FGHIJ"]}'
   op -X PUT "$H/api/admin/keys/acknowledgements" -d '{"diskEncryption":true}'   # once the disk is encrypted
   ```
   Then set `OPENPHOTOS_KEY_DIR_READ_ONLY=true` in `.env` and run `docker compose up -d api`.
4. **Bucket.** Connect it (the check runs first and nothing is saved if a step fails; credentials
   are sealed with the master key):
   ```sh
   op -X PUT "$H/api/admin/storage" -d '{"provider":"s3","bucket":"my-openphotos","region":"eu-west-1",
     "credentials":{"accessKeyId":"AKIA...","secretAccessKey":"..."}}'
   ```
   For the bundled SeaweedFS, create the bucket once, then connect it with its endpoint:
   ```sh
   echo 's3.bucket.create --name openphotos' | docker compose exec -T seaweedfs weed shell
   op -X PUT "$H/api/admin/storage" -d '{"provider":"s3","bucket":"openphotos","region":"us-east-1",
     "endpoint":"http://seaweedfs:8333","pathStyle":true,"credentials":{"accessKeyId":"<id>","secretAccessKey":"<secret>"}}'
   ```
5. Open `https://photos.example.com`, sign in, and upload.

`scripts/deploy_smoke.py` runs exactly these steps in CI, plus an upload, so it is a working
reference if a step fails.

### Sharing albums and email

Members can share an album with other people by email; recipients view and download it, and
contributors can add their own photos. Everyone needs an account: nothing in a shared album can be
seen without signing in as the person it was shared with. The details are in
[docs/design/security.md, section 5](./design/security.md#5-album-sharing).

* **Sharing with someone who has no account** creates a member invite, like **Invite** in the
  admin page. The sharer gets the link (`https://<domain>/invite#...`) to pass on. When the person
  signs up with the email the album was shared with, the album appears for them. By default only
  the owner and admins can do this; a member gets "ask an admin to invite them first". Set
  `OPENPHOTOS_MEMBERS_CAN_INVITE=true` in `.env` to let every member bring new people onto your
  instance this way, then `docker compose up -d api worker`.
* **Links** use `OPENPHOTOS_PUBLIC_URL`, which `compose.yml` sets to `https://${OPENPHOTOS_DOMAIN}`
  for the auth service, the api and the worker. If you run the server yourself, set it on the api
  and the worker to the address people open.
* **Email (optional).** With `OPENPHOTOS_SMTP_HOST` and `OPENPHOTOS_SMTP_FROM` set (and usually
  `OPENPHOTOS_SMTP_USER` and `OPENPHOTOS_SMTP_PASSWORD`), each share sends one plain-text mail
  from the worker: "<name> shared the album <title> with you: <link>", with the invite link for a
  new person. Port 587 uses STARTTLS and 465 implicit TLS (`OPENPHOTOS_SMTP_PORT`,
  `OPENPHOTOS_SMTP_STARTTLS`). A mail error never fails the share: it is retried twice, then
  logged as `share mail for share ... not sent` in `docker compose logs worker`. Without SMTP nothing is sent
  and the sharer passes the link on. Any SMTP relay works (your mail provider's, or a
  transactional service); the worker needs outbound access to it.
* **Downloads.** A whole album or a selection downloads as one ZIP, up to
  `OPENPHOTOS_DOWNLOAD_MAX_FILES` files (default 10,000). Files are not recompressed, so the
  archive is as large as the originals and streams as it is read from the bucket.
* **Revoking** a share stops access at once, but a recipient keeps what they already downloaded.

## 6. Secrets and the master key

| Secret | Where | Notes |
|---|---|---|
| `POSTGRES_PASSWORD` | `.env` | Hex, because it goes into a connection URL. The database keeps the password it was initialised with: to change it, run `ALTER ROLE openphotos PASSWORD '...'` in `docker compose exec db psql -U openphotos`, then update `.env` and `docker compose up -d` |
| `BETTER_AUTH_SECRET` | `.env` | Signs session cookies; shared by `auth` and `api`. Changing it signs everyone out |
| `OPENPHOTOS_SETUP_TOKEN` | `.env` (optional) | Useless once the owner exists; you may delete it then |
| Bucket credentials | Postgres, sealed | Entered in step 4, sealed under a key derived from the master key, never returned or logged |
| Master key | `./keys/master.key` | The root of the encryption. See below |
| Recovery kit | Offline only | The master key written out. Paper or a password manager, never the bucket, never only on the server |

Each service gets only the variables it needs (compose passes them one by one; there is no shared
env file inside containers): `auth` never sees the master key or the bucket, the `worker` never
sees `BETTER_AUTH_SECRET`. Anyone who can run `docker` on the host can read all of them
(`docker inspect`); treat Docker access as root access.

**The master key file.** Key setup creates `master.key` with mode 0600, owned by uid 10001, and
the server refuses to start (`master_key_permissions`) if it becomes readable by others. The
`worker` mounts the key directory read-only. The `api` mounts it read-write only while
`OPENPHOTOS_KEY_DIR_READ_ONLY=false`, because key setup and master-key rotation write there
(`master.key.next`, `master.key.prev`). Keep it `true` the rest of the time.

**Back up the recovery kit offline.** Without the kit and the key file nobody can read the photos,
not even the project. Keep the key file out of the backup that holds the database (a backup with
both, plus the bucket, is everything). Every six months the status asks you to type two groups of
the kit again; do it.

Lost the key file but have the kit: `docker compose run --rm api openphotos keys restore-file`
(with `OPENPHOTOS_KEY_DIR_READ_ONLY=false`). Kit lost or exposed: rotate the master key
(`server/README.md`, "Master-key rotation" and "Compromise response").

## 7. The bucket

Server-side details are in `server/README.md`:

* [Connecting your bucket](../server/README.md#connecting-your-bucket): the checks, what blocks
  saving, and how credentials are stored.
* [Recommended bucket settings](../server/README.md#recommended-bucket-settings): block public
  access, no versioning, abort incomplete multipart uploads.
* [Minimal permissions](../server/README.md#minimal-permissions) for AWS, S3-compatible services
  and GCS.
* [S3 and S3-compatible storage](../server/README.md#s3-and-s3-compatible-storage) (including the
  checksum note for R2 and B2) and [Google Cloud Storage](../server/README.md#google-cloud-storage).
* **Cloudflare R2:** the wizard has a **Cloudflare R2** option (account ID, bucket and an R2 API
  token); creating the bucket and a token scoped to it is step by step in
  [deploy-cloudflare.md, option A](./deploy-cloudflare.md#2-option-a-recommended-vps-cloudflare-dns-dns-only-and-r2).

To configure the bucket through the environment instead of the wizard, add the
`OPENPHOTOS_STORAGE_*` variables to both `api` and `worker` in a `compose.override.yml`; the
wizard is then read-only. `openphotos backup restore` always needs these variables, because it
starts from an empty database ([section 8](#8-backups-and-restore)).

### Video scratch space

ffmpeg needs real files, so while a video is probed and transcoded the worker writes the
**decrypted** original and the proxy to `OPENPHOTOS_SCRATCH_DIR` (one 0700 directory per job,
removed when the job ends; details in
[server/README.md, "Where the decrypted video lives"](../server/README.md#where-the-decrypted-video-lives)).
`compose.yml` mounts a tmpfs there (`/run/openphotos/scratch`), so decrypted video stays in RAM
and never reaches a disk. Swap can still page it out: keep swap encrypted or off
([section 11](#11-operator-responsibilities)).

* **Size.** A transcode needs about twice the original's size (the original, room for the proxy
  up to 4 GiB, and 64 MiB). `OPENPHOTOS_SCRATCH_SIZE=2g` (the default) takes originals up to
  about 1 GiB: some 8 minutes of 1080p or 2 minutes of 4K phone video. The space is checked
  before anything is written, so a larger video gets no poster, thumbnail or proxy: its video job
  is retried and ends in the dead-job list (`GET /api/admin/jobs/stats`) with the free and needed
  sizes. The original is stored and can be downloaded. Raise the size and rerun the job.
* **Memory.** tmpfs pages count against the worker's memory limit. Keep `OPENPHOTOS_WORKER_MEMORY`
  at least 3 GiB above the scratch size (defaults: 2g scratch, 5g worker), and make sure the host
  has that much memory to spare.
* **Long videos on a small host.** Instead of a large tmpfs, point the scratch directory at a
  directory on the **encrypted** disk in a `compose.override.yml`: replace the tmpfs entry with a
  bind mount (owned by uid 10001, mode 0700) at `/run/openphotos/scratch`. After a crash the
  decrypted files stay there until the next video job removes them (after two days), so this is
  only acceptable on an encrypted volume.

`OPENPHOTOS_VIDEO_PROXY=off` (on the worker) skips transcoding; probing and the poster frame still
use the scratch space.

### Thumbnail cache

A photo grid asks for hundreds of thumbnails at a time, and each one is a request to your bucket.
The `api` container keeps the small ones (thumbnails and small previews, at most 512 KiB each;
never originals, never video) on its own disk, in the `api-cache` volume at
`/var/cache/openphotos`, so a thumbnail is read from the bucket once. A bucket request costs tens
of milliseconds and, on a cloud bucket, a little money; a cache hit costs neither.

* **It holds ciphertext only.** Each cached file is an encrypted object exactly as the bucket
  stores it (it starts with `OPHE`, and without the library key it is as unreadable as the bucket
  itself). The API decrypts and verifies it on every request, as it does for a bucket read.
  Plaintext is never cached on the server. A copy of the volume is no more useful to a thief than a
  copy of the bucket, but it is still your data: keep it on the same encrypted disk as the rest
  ([section 11](#11-operator-responsibilities)).
* **Size.** `OPENPHOTOS_CIPHERTEXT_CACHE_BYTES` (in `.env`, default 2 GiB; at least 1 MiB). The
  least recently used files are removed to stay under it. About 2 GiB holds roughly 100,000
  thumbnails of the two sizes at 10 and 30 KB. The volume needs that much free space.
* **Safe to delete.** It is only a copy: `docker compose stop api && docker volume rm
  openphotos_api-cache` loses nothing. A damaged file is detected and replaced from the bucket.
* **Off.** Remove `OPENPHOTOS_CIPHERTEXT_CACHE_DIR` and `OPENPHOTOS_CIPHERTEXT_CACHE_BYTES` from
  the `api` service in a `compose.override.yml` (or leave `OPENPHOTOS_CIPHERTEXT_CACHE_DIR` unset
  when running the server yourself, as in development).
* Run one `api` container per cache volume.

## 8. Backups and restore

**What to back up.**

| What | How |
|---|---|
| The database | `openphotos backup create`: `pg_dump` (version 16, in the image) streamed through the encryption into `backups/` in the bucket. Plaintext never touches the disk |
| Photos and derivatives | They are in your bucket, encrypted. Use the provider's replication or a second bucket if you want a copy |
| The recovery kit | Offline, by you |
| `.env` | Somewhere safe, separate from the kit |

**Schedule it with host cron** (the worker has no scheduler yet). As the user that runs compose:

```cron
# m h dom mon dow
17 3 * * * cd /opt/openphotos && docker compose exec -T worker openphotos backup create >> /var/log/openphotos-backup.log 2>&1
```

Retention is applied after each backup (14 daily and 8 weekly by default,
`OPENPHOTOS_BACKUP_KEEP_*`). The key status warns when the last backup is older than 48 hours.
`docker compose exec worker openphotos backup list` shows them.

**Restore** (needs only the bucket and the kit; details in
[server/README.md, "Encrypted database backups"](../server/README.md#encrypted-database-backups)):

1. Stop the services that write: `docker compose stop proxy auth api worker`.
2. Start from an empty database: `docker compose down` then `docker volume rm openphotos_db-data`
   (**this deletes the current database**; on a new host there is nothing to delete), then
   `docker compose up -d db`.
3. Put the kit into `./keys/master.key` (one line, mode 0600, owner 10001; use an editor, not the
   shell history), or run `openphotos keys restore-file` later.
4. Run the restore with the bucket given through the environment:
   ```sh
   docker compose run --rm --no-deps \
     -e OPENPHOTOS_STORAGE_PROVIDER=s3 -e OPENPHOTOS_STORAGE_S3_BUCKET=my-openphotos \
     -e OPENPHOTOS_STORAGE_S3_REGION=eu-west-1 \
     -e OPENPHOTOS_STORAGE_S3_ACCESS_KEY_ID=... -e OPENPHOTOS_STORAGE_S3_SECRET_ACCESS_KEY=... \
     worker openphotos backup restore
   ```
5. `docker compose up -d` (migrations run first, see below).

**Restore drill.** Do it now and then into a scratch database (`--database-url`), so you know it
works before you need it.

## 9. Upgrades and migrations

```sh
git pull                       # read the release notes first
docker compose build --pull    # rebuild on the pinned bases
docker compose up -d
```

**How migrations run.** The one-shot `migrate` service runs `alembic upgrade head` on every
`docker compose up`. `auth`, `api` and `worker` wait until it has exited successfully
(`depends_on: service_completed_successfully`), so no service ever runs against an older schema.
The migration environment takes a Postgres advisory lock inside the migration transaction
(`server/migrations/env.py`): if two runs start at once (a second host, or `docker compose run
migrate` by hand), the second waits for the first to commit and then finds nothing left to do. A
failed migration rolls back completely (Postgres runs the DDL in the same transaction), the
services do not start, and `docker compose logs migrate` says why.

Take a backup before upgrading (`docker compose exec -T worker openphotos backup create`).
Downgrades are not supported; restore the backup instead.

The base images are pinned by digest in the Dockerfiles and `compose.yml`. Security fixes in them
reach you when a release updates the pins; `docker compose build --pull` alone does not change a
pinned base.

## 10. Monitoring

* **Health.** `docker compose ps` shows each healthcheck. `GET /api/health` answers `200
  {"status":"ok"}`, or `503 {"status":"key_error","code":...}` when the master key is missing,
  damaged or wrong (the API then refuses every request; the `code` says why). `GET
  /api/auth/health` is the auth service's liveness. Point an external monitor at both.
* **Worker.** It has no port. A key error makes it exit with code 3 (`docker compose ps` shows it
  restarting). `GET /api/admin/jobs/stats` (owner) shows queue depth, the oldest waiting job and
  dead jobs with their errors.
* **Logs.** Every service logs JSON lines to stdout; Docker keeps 5 files of 10 MB per container.
  `docker compose logs -f api worker`. The proxy's access log is in `docker compose logs proxy`
  (cookies and authorization headers are redacted).
* **Backups and keys.** `GET /api/admin/keys` (owner) reports the last backup, a warning when it is
  overdue, and kit check reminders.
* **Audit log.** `GET /api/admin/audit-log` (owner): sign-ins, failed sign-ins, user, key and
  storage changes, with the client address.

## 11. Operator responsibilities

Running an instance for other people means holding their photos. These are yours:

1. **Disk encryption.** Put Docker's data directory (the `db-data` volume), the key directory and
   swap on an encrypted disk (LUKS, FileVault, BitLocker). Postgres holds file names, dates,
   locations, tags and (later) face data in plaintext; only disk encryption protects them on a
   stolen or discarded disk. The server cannot check this; acknowledge it in step 3 once true.
2. **The recovery kit and restore drills** ([sections 6](#6-secrets-and-the-master-key) and
   [8](#8-backups-and-restore)).
3. **Host firewall.** Allow inbound 80/443 (and SSH) only. Docker publishes only the proxy's ports,
   but Docker's port publishing bypasses some host firewalls (ufw): bind to a specific address if
   the host has interfaces you do not want to listen on. Restrict outbound traffic from the host
   to what it needs (your bucket, ACME, package mirrors) if you can; the worker parses untrusted
   files ([docs/design/security.md](./design/security.md#6-known-gaps)).
4. **Updates.** Keep the host OS and Docker patched, and upgrade OpenPhotos when a release fixes a
   security issue (watch the repository's releases and advisories).
5. **The bucket.** Least-privilege credentials, public access blocked, billing alerts at your
   provider.
6. **Who has accounts.** Members must know that the operator can technically read everything in
   the instance (the invite screen says so). Remove accounts that are no longer used.
7. **Face grouping** (when it arrives) has legal obligations in some places; read
   [06 section 7](./product-plan/06-faces-and-people.md#7-operator-responsibilities) before turning
   it on.

### Licences of bundled codecs

The server image bundles free-software decoders and, for video proxies, an encoder. This is
information, **not legal advice**; the details and sources are in
[docs/design/codecs.md section 9](./design/codecs.md#9-licence-review-of-the-published-images-op-032).

* **ffmpeg** (Debian 13's build) is under the GPL (version 2 or later), together with libx264 and
  libx265. OpenPhotos runs it only as a separate program, so its licence does not apply to
  OpenPhotos' own code. The image also carries LGPL libraries (libvips, libheif, libde265, LibRaw
  inside the `rawpy` wheel, `psycopg`) as replaceable shared libraries, and the usual Debian
  packages. All licence texts are in the image (`/usr/share/doc/<package>/copyright`,
  `/usr/share/common-licenses/`).
* **Source code.** If you only build or run the image yourself, you receive the sources from Debian
  and PyPI and owe nothing further. If you publish or hand the image to others, the GPL and LGPL
  oblige you to give them the corresponding source. The image contains a written offer for this
  (`/usr/share/doc/openphotos/SOURCE-OFFER.txt`, also in `THIRD_PARTY_NOTICES.md`); keep it in the
  image, and keep the image's package list (`/usr/share/openphotos-native-components.txt`, which also
  records the ffmpeg build configuration). Nothing in the image is modified; the sources are the
  Debian 13 source packages of those versions (`apt-get source`, `snapshot.debian.org`).
* **Replacing a library** (LGPL): derive your image from ours and install other packages, or build
  from `server/Dockerfile`. For LibRaw, install `rawpy` from source against your own LibRaw
  (`uv sync --no-binary-package rawpy`).
* **Patents are a separate matter.** A free-software licence does not grant patent rights. H.264
  (AVC), HEVC (H.265, which HEIC photos use) and AAC are covered by patents that are licensed
  through pools (Via LA, Access Advance) and by some holders outside them. Whether you need a
  licence depends on your country and on whether you distribute the software or only run it for
  yourself; this project has not obtained one. Using it at home for your own photos is the usual
  case. If you run it for a business or distribute images, ask a lawyer. AV1 (AVIF), VP9, Opus
  and WebP are offered royalty-free by their authors, though some outsiders have asserted claims.
* **Ways to reduce the exposure,** from smallest to largest: set `OPENPHOTOS_VIDEO_PROXY=off` on
  the worker (no H.264 or AAC is ever produced; videos that browsers cannot play are served as the
  original, see [Video scratch space](#video-scratch-space)); point `OPENPHOTOS_FFMPEG_PATH` and
  `OPENPHOTOS_FFPROBE_PATH` at your own ffmpeg build, for instance an LGPL-only one; build the image
  without `libheif-plugin-libde265` (HEIC photos are then stored but get no thumbnail); or build
  ffmpeg yourself without libx264 and libx265. A royalty-free (VP9) proxy setting is described in the
  design notes but not implemented; the default proxy stays H.264 because Safari plays it
  everywhere.

## 12. Hardening reference

What `compose.yml` and the images do, and how CI checks it (`.github/workflows/deploy-smoke.yml`):

| Measure | Where |
|---|---|
| Only the proxy publishes ports; db, auth, api, SeaweedFS on internal networks | `compose.yml` networks; the smoke test checks published ports and that the proxy cannot resolve `db` and `auth` cannot reach the internet |
| Every container non-root (web 10002, server 10001, auth 1000, Postgres 999, SeaweedFS 1000) | Dockerfiles `USER`, `user:` in compose |
| Read-only root filesystem, `/tmp` on tmpfs, decrypted video only on a size-limited tmpfs in the worker; writable state only in named volumes (the API's thumbnail cache is ciphertext) | `read_only`, `tmpfs`; the smoke test checks the worker's scratch directory is a tmpfs and that the API's cache holds only `OPHE` objects |
| All capabilities dropped, `no-new-privileges` | `cap_drop: [ALL]`, `security_opt`; Caddy binds 80/443 through the namespaced `net.ipv4.ip_unprivileged_port_start` sysctl, with its file capability removed |
| Memory, CPU and PID limits; restart policies; log rotation | `deploy.resources.limits`, `restart`, `logging` |
| Base images pinned by digest, multi-stage builds, no compilers or package managers in the runtime images (pip, npm, corepack removed), code owned by root | Dockerfiles |
| Auth image without Vitest, Vite and other dev-only packages | `auth/scripts/prune-production.mjs` |
| `pg_dump`/`pg_restore` 16 from the PostgreSQL apt repository, signing key vendored | `server/Dockerfile`, `server/docker/apt.postgresql.org.asc` |
| SBOM (SPDX) for every image; Grype scan, failing on critical vulnerabilities with a fix | `images` job |
| Security headers (HSTS, CSP identical to the client's, nosniff, frame denial, Referrer-Policy, Permissions-Policy, COOP, CORP) | `deploy/Caddyfile`; `scripts/check-csp.mjs`; the smoke test checks them on `/`, `/api/health` and `/api/auth/*` |
| Request bodies: 16 MiB for upload parts (8 MiB by default), 1 MiB for everything else | `deploy/Caddyfile` `request_body` |
| Client address: Caddy ignores client-sent `X-Forwarded-For`; auth and api trust it only from the proxy's fixed address | `OPENPHOTOS_FORWARDED_ALLOW_IPS`, `OPENPHOTOS_PROXY_IP`; the smoke test signs in with a spoofed header and checks the audit log |

**Referrer-Policy** is `strict-origin-when-cross-origin`, not `no-referrer`: with `no-referrer`,
browsers send `Origin: null` on same-origin `fetch()` POSTs, and the auth service's origin check
would refuse every sign-in.

**CSP.** The proxy sends the same policy as `vite preview` (`vite.config.ts`), including
`frame-ancestors 'none'`. `index.html` keeps the policy as a `<meta>` tag (without
`frame-ancestors`, which browsers ignore there) so a build served by any other server is still
covered; both policies apply and they agree. `scripts/check-csp.mjs` fails CI if they drift.

## 13. Troubleshooting

| Symptom | Likely cause and fix |
|---|---|
| `docker compose up` fails with `Pool overlaps with other one on this address space` | The fixed proxy subnet collides with another network. Set `OPENPHOTOS_PROXY_SUBNET` and `OPENPHOTOS_PROXY_IP` (inside it) in `.env` |
| `bind source path does not exist: .../keys` | Create the key directory first ([section 4](#4-install)) |
| `migrate` exits non-zero; nothing else starts | `docker compose logs migrate`. A wrong `POSTGRES_PASSWORD` (changed after the volume was created, see [section 6](#6-secrets-and-the-master-key)) or a failed migration |
| Browser shows a certificate error | DNS does not point at the host yet, or ports 80/443 are not reachable from the internet. `docker compose logs proxy` shows the ACME error. Let's Encrypt rate-limits repeated failures: fix DNS first |
| `/api/health` answers 503 `key_error` | The `code` names the problem: `master_key_missing` (file gone: restore it from the kit), `master_key_permissions` (`chmod 600`, owner 10001), `master_key_mismatch` (wrong kit). See `server/README.md`, "Startup checks" |
| Key setup fails with a permission error | The key directory is not owned by uid 10001, or `OPENPHOTOS_KEY_DIR_READ_ONLY=true` during setup |
| Sign-in answers 403 `INVALID_ORIGIN` or similar | Requests must come from `https://<OPENPHOTOS_DOMAIN>`. A different host name or port in the browser is a different origin |
| Everyone shares one rate limit; the audit log shows one address | Another proxy is in front of Caddy: see [3.3](#33-another-proxy-in-front) |
| Uploads fail with 413 | A part larger than 16 MiB: raise `max_size` in the upload-part block of `deploy/Caddyfile` if you raised `OPENPHOTOS_UPLOAD_PART_SIZE_BYTES` |
| The worker keeps restarting | `docker compose logs worker`: exit code 3 is a key error (as for `/api/health`); an out-of-memory kill means `OPENPHOTOS_WORKER_MEMORY` is too low for your largest images plus a full video scratch tmpfs ([Video scratch space](#video-scratch-space)) |
| `backup create` fails with `pg_tool_failed` | `docker compose logs db`; the database must be Postgres 16 (the image's `pg_dump` is 16) |
| The auth service restarted after the database was briefly unavailable | Known: a request that hits a database outage can crash it (Docker restarts it). Tracked as a follow-up |

## 14. Maps

The map view (OP-045) works out of the box: the server image contains a world basemap (zoom 0-5, 15 MB,
OpenStreetMap data under the ODbL, credited on the map) and its fonts. Your browser asks only your own server
for tiles; there is no setting to use another tile host, and the CSP would block it.

The world map shows countries, borders, water and the larger places. To see streets and towns when zoomed in,
add a regional extract. It is stored in your bucket under `maps/` and drawn over the world map.

**Get an extract.** Any vector PMTiles v3 archive works. The usual source is a
[Protomaps](https://docs.protomaps.com/) basemap build cut to your region with the `pmtiles extract` tool,
for example Germany to zoom 12:

```bash
pmtiles extract https://build.protomaps.com/<date>.pmtiles germany.pmtiles --bbox=5.8,47.2,15.1,55.1 --maxzoom=12
```

(Build dates change daily; pick a current one from https://maps.protomaps.com/builds/.) Host the result
somewhere you can reach by address, or mount the file into the container. Then add it:

```bash
docker compose exec api openphotos maps add https://example.org/germany.pmtiles --name "Germany"
docker compose exec api openphotos maps list
docker compose exec api openphotos maps use world        # back to the world map only
docker compose exec api openphotos maps remove germany-1a2b3c4d
```

`add` streams the file into the bucket (no local disk space needed), checks that it is a valid PMTiles
vector archive and makes it the active map. If the file carries its own attribution it is shown; otherwise
"(c) OpenStreetMap contributors". The owner can see and switch archives with `GET /api/admin/maps` and
`PUT /api/admin/maps/active`.

**Sizes.** A rough guide for Protomaps basemap extracts: a city to zoom 14 is 20-100 MB; a country such as
Germany to zoom 12 is about 1-2 GB; a continent to zoom 10 is several GB; the whole planet to zoom 15 is well
over 100 GB. Archives live in the bucket (you pay for the storage and for the ranges read: a map pan reads a
few hundred KB, and your browser caches what it has seen). Nothing is stored on the server's disk; the world
map costs 16 MB of the image. Map files are **not encrypted** (public data, no photo content; see
`server/README.md`, "Maps").

**Backups.** `maps/` in the bucket is not part of the database backup and can be added again at any time.

**Reverse proxy.** `/api/maps/*.pmtiles` is served with `Range` support and must not be compressed or
buffered by a proxy in front of Caddy (the shipped Caddyfile does neither).

## 15. Deep zoom for large photos

Photos whose long edge is over 4096 px (most cameras from 16 MP up, 48 and 50 MP phone modes,
panoramas and scans; not 12 MP phone photos) get a **tile pyramid**, so the viewer can zoom to
full resolution without downloading the original. The worker makes it after the thumbnails, in
the same decoder sandbox and memory limits, and stores it in your bucket as **one encrypted object
per photo** (under `d/`, like the thumbnails). Nothing is kept on the server's disk: the scratch
space is used only while a job runs.

**Storage overhead.** The tiles are WebP at about 0.3 bytes per pixel, all levels included:

| Photo | Tiles | Pack size | Compared with the original |
|---|---|---|---|
| 24 MP (6000 x 4000) | 129 | about 7 MB | about 70% of a good JPEG, 25% of a RAW |
| 60 MP (9504 x 6336) | 346 | about 17 MB | about 70% of a good JPEG, 25% of a RAW |
| 100 MP (11648 x 8736) | 566 | about 30 MB (estimated) | |

As a rule of thumb, budget **+70% of bucket space for large JPEG originals and +25% for RAW
files**. A library of 50,000 photos from a 24 MP camera needs about 350 GB more. Each pack is one
object and one upload, so the object count grows by one per large photo, and viewing a tile costs
one ranged read of your bucket the first time (the `api` container's cache keeps recently seen
tiles, still encrypted; see [section 7](#7-the-bucket), "Thumbnail cache"; cached tiles are pieces
of a pack, so only the first piece of each pack starts with `OPHE`).

**Existing libraries.** After an upgrade, large photos that predate deep zoom are tiled in the
background, newest first, `OPENPHOTOS_TILES_BACKFILL_BATCH` (100) at a time per library, checked
every `OPENPHOTOS_TILES_BACKFILL_INTERVAL_MINUTES` (10; 0 = no backfill). Tiling takes about 6
seconds of one core for a 24 MP photo and 18 seconds for 60 MP, so 100,000 large photos keep one
worker core busy for one to three weeks; new uploads always go first.

**Settings** (in the `worker` service's environment, for example in a `compose.override.yml`):
`OPENPHOTOS_TILES=off` stops making pyramids (existing ones stay
and are still served); `OPENPHOTOS_TILES_MIN_LONG_EDGE` (4096) raises the size threshold, which
is the simplest way to save space. Trashed photos lose their pyramid with the rest of their files
when they are purged.
