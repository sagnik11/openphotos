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
16. [Behind Cloudflare (VPS)](#16-behind-cloudflare-vps): R2, Cloudflare DNS, Tunnel, proxy

To run OpenPhotos on Cloudflare itself (Workers and Containers, no server of your own), follow
[deploy-cloudflare.md](./deploy-cloudflare.md) instead.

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
[section 16](#16-behind-cloudflare-vps): keep the record **DNS only** (grey cloud), so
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
[section 16](#16-behind-cloudflare-vps) for what they change and what Cloudflare then sees.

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

### Sharing albums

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
* **Mail.** If the server can send [email](#email), each share sends one plain-text mail: "<name>
  shared the album <title> with you: <link>", with the invite link for a new person. A mail error
  never fails the share: it is tried three times, then logged as `share mail for share ... not sent` in
  `docker compose logs worker`. Without mail the sharer passes the link on.
* **Downloads.** A whole album or a selection downloads as one ZIP, up to
  `OPENPHOTOS_DOWNLOAD_MAX_FILES` files (default 10,000). Files are not recompressed, so the
  archive is as large as the originals and streams as it is read from the bucket.
* **Revoking** a share stops access at once, but a recipient keeps what they already downloaded.

### Shared library

Off by default. The owner can let the people they invite see everyone's photos, under **Users** in the
app (there is no variable for it). Accounts from an invite made there are included; accounts from an
album share are not. See the [user guide](./USER_GUIDE.md#shared-library).

### Email

Optional. With it, whoever forgets their password (the owner too) can have a link sent to them from
the sign-in page, and shares and their invites go out by mail. Without it you make reset links
yourself under **Users**, and nobody can make one for you: keep a passkey or a password manager.

**On Cloudflare** (Workers and Containers) follow
[Send mail with Cloudflare](./deploy-cloudflare.md#send-mail-with-cloudflare) instead. The rest of
this section is for `docker compose`.

Any SMTP server works: your mail provider's, or a service for sending mail. Put its settings into
`.env`, then run `docker compose up -d`:

```sh
OPENPHOTOS_SMTP_HOST=smtp.example.com
OPENPHOTOS_SMTP_PORT=587
OPENPHOTOS_SMTP_USER=...
OPENPHOTOS_SMTP_PASSWORD=...
OPENPHOTOS_SMTP_FROM=OpenPhotos <photos@example.com>
```

* Mail is on when the host and the sender are both set. Port 465 is encrypted from the start; any other
  port uses STARTTLS, unless `OPENPHOTOS_SMTP_STARTTLS=false` (only for a mail server on the same
  machine: the password and the links would cross the network unencrypted).
* **Try it:** sign in as the owner, open **Users**, and press **Send a test mail** under **Email**. It
  goes to your own address, and the page says whether the mail server took it, or why not. Do this once:
  the "Forgot password?" page never says that something went wrong, because it must not tell strangers
  who has an account here.
* The worker sends the mails, so it needs outbound access to the mail server. The auth service only
  learns that mail is on, never the settings.
* A link works once, for one hour, and one account gets at most three mails an hour. The rules are in
  [docs/design/security.md, section 5](./design/security.md#forgotten-passwords).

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
(with `OPENPHOTOS_KEY_DIR_READ_ONLY=false`). Kit lost or exposed: rotate the master key on
**Account > Keys** (also with `OPENPHOTOS_KEY_DIR_READ_ONLY=false`; details in `server/README.md`,
"Master-key rotation" and "Compromise response").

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
  [deploy-cloudflare.md, steps 4 and 5](./deploy-cloudflare.md#4-create-the-r2-bucket), and
  connecting it in [section 16.2.4](#1624-connect-r2-in-the-setup-wizard).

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
  about 900 MiB: some 8 minutes of 1080p or 2 minutes of 4K phone video (a sixteenth of the space
  stays free). The space is checked before anything is written. A video up to about twice that
  size gets its poster and thumbnails but no proxy, and a larger one gets neither; the original is
  stored, can be downloaded, and plays where the browser can play it. Raise the size to have
  larger videos converted.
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
| The database | Nothing to do: the worker backs it up every day and after larger changes, encrypted, into `backups/` in the bucket. Plaintext never touches the disk |
| Photos and derivatives | They are in your bucket, encrypted. Use the provider's replication or a second bucket if you want a copy |
| The encryption keys of the libraries | The server keeps wrapped copies in the bucket (`keys/`, `meta/`) and checks them every 15 minutes. **Do not delete them**, and include them if you copy the bucket: without the database, the photos can only be opened with them and the recovery kit. **Admin > Storage** shows whether they are complete |
| The recovery kit | Offline, by you |
| `.env` | Somewhere safe, separate from the kit |

**The worker makes a backup every day**, the first within about an hour of connecting the bucket, and
sooner after a large upload or many edits: when at least 25 photos or albums changed, nothing changed for
30 minutes, and the last backup is at least 6 hours old. Retention is applied after each one: all of the
last week, one for each of 14 days and 8 weekly ones by default (`OPENPHOTOS_BACKUP_KEEP_*`).
**Admin > Storage** shows the last good backup, how many photos were added since, why the last one failed,
and a warning when it is older than 48 hours. If you added a cron job for `openphotos backup create`
for an earlier version, you can remove it; with both you only get a few more backups.

`docker compose exec worker openphotos backup list` shows them, and
`docker compose exec worker openphotos backup create` makes one now, for example before an upgrade.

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

Photos uploaded after the backup was made are still in the bucket, but the restored server does not
show them. It never deletes them. **Admin > Storage** says how many there are, and **Bring them back** there
makes them photos again, without their names, albums and corrected dates. Photos you took out of
the Trash after the backup are in it again: nothing is deleted from the Trash by itself until you press
**The Trash is in order** there.

Prefer this restore to your database host's own, or to an old snapshot of the database's disk. Those put an
older copy back without OpenPhotos knowing. The originals stay in the bucket then too, but photos you took
out of the trash since are in the trash again. OpenPhotos normally notices and holds the trash as above, but
not if that copy is newer than the last backup in the bucket.

**Only the files, without a server.** `openphotos recover` writes every original to a folder, decrypted
and checked, with nothing but the bucket and the recovery kit: no database and no running server. It takes
names, dates and albums from the newest backup, and works without one too. The steps for Windows, macOS
and Linux are in [deploy-cloudflare.md, section 23](./deploy-cloudflare.md#23-get-your-files-back-without-the-site);
for another provider than R2, use the `OPENPHOTOS_STORAGE_*` values of your bucket in `recover.env`. It only
reads from the bucket, so you can try it at any time. The bundled SeaweedFS bucket can only be reached from
its own Docker network: start it (`docker compose --profile seaweedfs up -d seaweedfs`), use the endpoint
`http://seaweedfs:8333`, and add `--network openphotos_bucket` after `docker run`.

**Restore drill.** Do it now and then into a scratch database, so you know it works before you need
it: put the scratch database's URL into a file, mount it, and add `--database-url-file <path>`.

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
services do not start, and `docker compose logs migrate` says why. While a table is in use for
long, by a backup for example, the migration tries again for about five minutes and then fails
without having changed anything: run `docker compose up -d` again later.

Take a backup before upgrading (`docker compose exec -T worker openphotos backup create`).
Downgrades are not supported; restore the backup instead.

The base images are pinned by digest in the Dockerfiles and `compose.yml`. Security fixes in them
reach you when a release updates the pins; `docker compose build --pull` alone does not change a
pinned base.

### Open tabs and installed apps after an upgrade

The web app can be installed on phones and computers. Its service worker (`public/sw.js`) keeps only a small offline page, never the app or anything from your server, so an upgrade reaches every tab and installed app on its next load. A tab that stayed open may say "This page did not load" once, with a **Reload** button.

If the worker ever causes trouble, switch it off for everyone: set `ENABLED` to `false` in `public/sw.js`, rebuild and deploy. Each browser removes it on its next visit. Do not delete the file: browsers would keep the old worker.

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
| `pg_dump`/`pg_restore` 16, 17 and 18 from the PostgreSQL apt repository, signing key vendored | `server/Dockerfile`, `server/docker/apt.postgresql.org.asc` |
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
| Somebody asked for a reset link and no mail came | Look in the spam folder first. Then **Users > Send a test mail**: it says what is wrong. If the test arrives, the address has no account here or is disabled, or had three mails within the hour; the audit log has the reason under `user.forgot_password` |
| Everyone shares one rate limit; the audit log shows one address | Another proxy is in front of Caddy: see [3.3](#33-another-proxy-in-front) |
| Uploads fail with 413 | A part larger than 16 MiB: raise `max_size` in the upload-part block of `deploy/Caddyfile` if you raised `OPENPHOTOS_UPLOAD_PART_SIZE_BYTES` |
| The worker keeps restarting | `docker compose logs worker`: exit code 3 is a key error (as for `/api/health`); an out-of-memory kill means `OPENPHOTOS_WORKER_MEMORY` is too low for your largest images plus a full video scratch tmpfs ([Video scratch space](#video-scratch-space)) |
| **Admin > Storage** says the last database backup failed | The line under it says why. The image can back up PostgreSQL 16, 17 and 18. For `pg_tool_failed`, also see `docker compose logs db` |
| The auth service restarted after the database was briefly unavailable | Known: a request that hits a database outage can crash it (Docker restarts it). Tracked as a follow-up |

## 14. Maps

The map view (OP-045) works out of the box: the server image contains a world basemap (zoom 0-5, 15 MB,
OpenStreetMap data under the ODbL, credited on the map) and its fonts. Your browser asks only your own server
for tiles; there is no setting to use another tile host, and the CSP would block it.

Place names work the same way: the server image contains the GeoNames gazetteer (25 MB, CC BY 4.0), and the
worker looks up the country, region and city of each photo in it. Nothing is sent to a geocoding service.
Photos uploaded before an update are named in the background, 10 000 every ten minutes.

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

### Smart search and people

The `worker` looks at your photos to find them by what they show, and to group them by the people
in them. Both are on by default and run on your server only: no photo leaves it. The one outside
request is the download of the model files (about 250 MB in all) from huggingface.co, once, by the
worker; they are checked and then kept in your bucket. Uploads, thumbnails and videos always go
first.

You can switch both off, or delete what they have stored, in the app. To never have them at all, put
`OPENPHOTOS_SMART_SEARCH=off` or `OPENPHOTOS_FACES=off` in `.env` and run `docker compose up -d`.

The owner can also have the text in photos read (signs, screenshots, documents), so that a search finds
the words. That is off until the owner turns it on in the app; the worker then fetches 23 MB of models and
takes up to about 1.7 GB of memory for all three, without the decoder and video. What it reads can hold bank details and the like: it is stored
encrypted, only the owner of a photo finds or sees it, and it is not in backups. `OPENPHOTOS_TEXT=off`
removes the feature.

A search needs about 350 MB of memory in the `api` for a few minutes, and 1.5 KB for each photo. The
default limit of 1 GB is enough for some ten thousand photos; for many more, raise
`OPENPHOTOS_API_MEMORY`.

Grouping people stores a numeric description of each face. That is biometric data, and in some
places you need the consent of the people in your photos.

### Connected apps

People can connect Claude to their own photos: it then finds and shows what they ask for, through
`https://<your domain>/mcp`. Nobody is connected until they sign in and say yes on a page of this
server, and everybody can end it under Account > Connected apps. What it can and cannot do is in
[connecting-agents.md](./design/connecting-agents.md). The owner can switch it off in the app; to
not have it at all, put `OPENPHOTOS_AGENTS=off` in `.env` and run `docker compose up -d`.

Claude on the web and on the phone reaches your server from Anthropic's network, so your domain has
to be reachable from the internet. Claude Code runs on your own computer and needs only that
computer to reach it.

The `auth` service has no way out to the internet, so it knows the two apps of Anthropic from a
copy of their descriptions. To connect other apps, it must be able to fetch theirs: give `auth` the
`egress` network in a `compose.override.yml`.

## 16. Behind Cloudflare (VPS)

This section is for running the Compose stack on your own host while using Cloudflare for DNS,
the R2 bucket, and optionally a Tunnel or the proxy. To run all of OpenPhotos on Cloudflare
instead (Workers, Containers, PlanetScale Postgres, no server of your own), follow
[deploy-cloudflare.md](./deploy-cloudflare.md).

* **Cloudflare R2** as the bucket that holds the encrypted photos;
* **Cloudflare DNS** for the host name;
* optionally **Cloudflare Tunnel**, for a host that cannot open ports 80 and 443.

Anything marked **verify on first deploy** could not be tested in CI (there is no Cloudflare
account there): check it the first time you go through the step, and tell us if it differs.

### 16.1 Which option

| | A: DNS only + R2 | B: Tunnel + R2 | C: orange cloud + R2 |
|---|---|---|---|
| Ports 80 and 443 open on the host | yes | **no** | yes |
| Who terminates TLS for browsers | Caddy, on your host | Cloudflare | Cloudflare |
| What Cloudflare sees | DNS queries, and the **encrypted** objects in R2 | **all traffic in plain text**, including photos and session cookies | **all traffic in plain text**, including photos and session cookies |
| How | [section 16.2](#162-option-a-recommended-vps-cloudflare-dns-dns-only-and-r2), **recommended** | [section 16.3](#163-option-b-cloudflare-tunnel), overlay `deploy/cloudflare/compose.tunnel.yml` | [section 16.4](#164-option-c-cloudflares-proxy-orange-cloud), not recommended |

**Use option A** unless your host cannot accept incoming connections on ports 80 and 443 (some
home connections, CGNAT, a locked-down network). Only then use option B. Option C gives nothing
that A does not, and costs what B costs (Cloudflare in the middle of every request); it is
documented for completeness only.

Photos are encrypted by the API on your host before they are written to the bucket, and the keys
never leave your host ([section 6](#6-secrets-and-the-master-key)).
So with option A Cloudflare stores ciphertext and never sees a photo. With B or C, Cloudflare
decrypts the TLS between browsers and your server, so it sees the photos as they are viewed and
uploaded (see [section 16.7](#167-trust-what-cloudflare-can-see)).

### 16.2 Option A (recommended): VPS, Cloudflare DNS (DNS only) and R2

You need: a Cloudflare account with your domain on Cloudflare DNS, a Linux VPS that meets
[section 2](#2-requirements), and a host name for OpenPhotos,
for example `photos.example.com`. Create the R2 bucket and a token for it first:
[deploy-cloudflare.md, steps 4 and 5](./deploy-cloudflare.md#4-create-the-r2-bucket).

#### 16.2.1 DNS record (DNS only)

In **DNS > Records** of your domain, add:

| Type | Name | Content | Proxy status | TTL |
|---|---|---|---|---|
| `A` | `photos` | your VPS's IPv4 address | **DNS only** (grey cloud) | Auto |
| `AAAA` | `photos` | your VPS's IPv6 address, if it has one | **DNS only** (grey cloud) | Auto |

The cloud icon must be **grey**. An orange cloud puts Cloudflare's proxy in front (option C,
with all its caveats) and is not what this option sets up.

If the zone has **CAA** records, allow Let's Encrypt (`letsencrypt.org`) and ZeroSSL
(`sectigo.com`), the CAs Caddy uses.

#### 16.2.2 Open the firewall

Allow inbound TCP 80 and 443 and UDP 443 (HTTP/3) to the VPS, in your provider's firewall and
on the host (for example `ufw allow 80/tcp`, `ufw allow 443/tcp`, `ufw allow 443/udp`). Port 80
is needed for the certificate challenge and the redirect to HTTPS. Nothing else needs to be open
except SSH for you.

#### 16.2.3 Install and start

On the VPS, follow [section 4](#4-install). In short:

```sh
git clone https://github.com/sagnik11/openphotos.git
cd openphotos
cp .env.example .env && chmod 600 .env
# edit .env: OPENPHOTOS_DOMAIN=photos.example.com, POSTGRES_PASSWORD, BETTER_AUTH_SECRET,
# and optionally OPENPHOTOS_SETUP_TOKEN (the commands that make them are in .env.example)
sudo install -d -o 10001 -g 10001 -m 700 ./keys
docker compose up -d --build
docker compose ps                                  # proxy, auth, api, db healthy; worker running
curl -fsS https://photos.example.com/api/health    # {"status":"ok",...}
```

Nothing Cloudflare-specific goes into `.env` for option A: the bucket is connected in the
browser. Do **not** start the `seaweedfs` profile; R2 replaces it.

Caddy gets a Let's Encrypt (or ZeroSSL) certificate for `photos.example.com` within a minute of
the first start, once the DNS record resolves to the VPS.

#### 16.2.4 Connect R2 in the setup wizard

Open `https://photos.example.com`. The wizard asks for the setup token (`docker compose logs auth
| grep 'Setup token'` if you left it empty), creates the owner account, shows the recovery kit
(write it down; it is shown once) and asks you to confirm two groups of it. Then, under
**Connect your bucket**:

1. **Provider**: **Cloudflare R2**.
2. **Cloudflare account ID**: from [deploy-cloudflare.md, step 5](./deploy-cloudflare.md#5-create-an-r2-api-token). The form checks it is 32 hexadecimal characters.
3. **Jurisdiction**: **Default**, or **European Union (EU)** if you chose the EU jurisdiction in
   step 4 of deploy-cloudflare.md.
4. **Bucket name**: from [deploy-cloudflare.md, step 4](./deploy-cloudflare.md#4-create-the-r2-bucket). Leave **Key prefix** empty unless the bucket is shared.
5. **Access key ID** and **Secret access key**: from [deploy-cloudflare.md, step 5](./deploy-cloudflare.md#5-create-an-r2-api-token).
6. **Test connection**, then **Save bucket**.

The form derives the rest: endpoint `https://<account_id>.r2.cloudflarestorage.com` (or
`https://<account_id>.eu.r2.cloudflarestorage.com` for the EU), region `auto`, path-style
addresses, and the checksum mode R2 needs ([deploy-cloudflare.md, "R2 notes"](./deploy-cloudflare.md#18-r2-notes)). The generic
**S3-compatible** option still works for R2 if you prefer to type the endpoint yourself.

What the check shows for R2 (**verify on first deploy**): the probe steps (connectivity, write,
read, range read, list, multipart, delete) **OK**; public access **OK** or **Unknown** (an
Object Read & Write token cannot read bucket settings, and the anonymous read of the probe is
refused); versioning and lifecycle **Unknown** for the same reason; **Region and egress costs**
says R2 has no egress fees. Unknown never blocks saving. A **Failed** step does: see
[section 16.8](#168-troubleshooting).

Then finish [section 5](#5-first-run) (disk-encryption
acknowledgement, read-only key directory) and set up backups
([section 8](#8-backups-and-restore)). Database backups go to the same R2
bucket, encrypted.

#### 16.2.5 Configure R2 through the environment instead (optional)

For scripted installs, the bucket can come from `OPENPHOTOS_STORAGE_*` variables on both `api`
and `worker` in a `compose.override.yml` instead of the wizard
([section 7](#7-the-bucket)). For R2:

```sh
OPENPHOTOS_STORAGE_PROVIDER=s3
OPENPHOTOS_STORAGE_S3_BUCKET=openphotos
OPENPHOTOS_STORAGE_S3_ENDPOINT_URL=https://<account_id>.r2.cloudflarestorage.com   # .eu.r2... for the EU
OPENPHOTOS_STORAGE_S3_REGION=auto
OPENPHOTOS_STORAGE_S3_PATH_STYLE=true
OPENPHOTOS_STORAGE_S3_ACCESS_KEY_ID=<access key id>
OPENPHOTOS_STORAGE_S3_SECRET_ACCESS_KEY=<secret access key>
# OPENPHOTOS_STORAGE_S3_CHECKSUM_MODE is not needed: unset means when_required for R2.
```

`openphotos backup restore` always reads these variables, so keep them at hand for a restore
even if you use the wizard.

### 16.3 Option B: Cloudflare Tunnel

For a host that cannot accept incoming connections on ports 80 and 443. Read
[section 16.7](#167-trust-what-cloudflare-can-see) first: **Cloudflare terminates TLS and sees all
traffic in plain text**, photos and session cookies included. If you can, finish the first-run
setup (owner account and recovery kit) before the tunnel is up, for example over an SSH port
forward, so the kit never passes through Cloudflare.

What the overlay [`deploy/cloudflare/compose.tunnel.yml`](../deploy/cloudflare/compose.tunnel.yml)
changes:

```
browser ──https──> Cloudflare ══ tunnel (outbound from your host) ══ cloudflared ──https──> proxy (Caddy) ──> auth, api
```

* A `cloudflared` container (Cloudflare's official image, pinned by digest, with the same
  hardening as every other container) dials out to Cloudflare. It sits at a fixed address on the
  internal frontend network (`OPENPHOTOS_CLOUDFLARED_IP`, default `172.31.253.20`).
* The proxy **publishes no ports** and leaves the `edge` network, so nothing listens on the host
  and Caddy has no route out. Caddy runs the `cloudflare-tunnel` edge mode
  ([`deploy/edge/cloudflare-tunnel.caddy`](../deploy/edge/cloudflare-tunnel.caddy)). Its
  certificate comes from its own internal CA (`tls internal`), because no ACME challenge can
  reach it. It trusts `CF-Connecting-IP` from the cloudflared address only, and passes that
  visitor address on to the auth service and the API for rate limits and the audit log.
* Browsers see Cloudflare's certificate for your host name, so HSTS and the `__Host-` session
  cookie work as before.

Do [steps 4 and 5 of deploy-cloudflare.md](./deploy-cloudflare.md#4-create-the-r2-bucket) (the R2 bucket and token) first; the
bucket is the same as in option A. Then:

#### 16.3.1 Create the tunnel

In the Cloudflare dashboard, open **Zero Trust > Networks > Tunnels** and choose **Create a
tunnel**. These labels are current as of this writing; **verify on first deploy**.

1. Connector type: **Cloudflared**. Name: `openphotos`. Save.
2. On **Install and run a connector**, choose **Docker**. The page shows a command ending in
   `--token eyJ...`. Copy only the token (the long `eyJ...` string). Do not run the command: the
   overlay runs cloudflared for you.
3. Continue to **Route traffic** (also called **Public Hostname** or **Published application
   routes**) and add one:

   | Field | Value |
   |---|---|
   | Subdomain | `photos` |
   | Domain | `example.com` |
   | Path | empty |
   | Service: Type | **HTTPS** |
   | Service: URL | `proxy:443` |

   Then open **Additional application settings**:

   | Section | Field | Value |
   |---|---|---|
   | TLS | **Origin Server Name** | `photos.example.com` (your `OPENPHOTOS_DOMAIN`) |
   | TLS | **No TLS Verify** | **On** |
   | HTTP Settings | **HTTP Host Header** | empty (cloudflared keeps the browser's host name) |
   | Everything else | | defaults |

   **No TLS Verify** is needed because Caddy's certificate comes from its internal CA, which only
   exists inside your Docker network; the connection never leaves your host. The origin server
   name makes Caddy pick the certificate and site for your host name.
4. Save. Cloudflare creates a **proxied** `CNAME` record `photos` pointing at
   `<tunnel id>.cfargotunnel.com`. If an `A` or `AAAA` record for `photos` exists (from option A),
   delete it first; the dashboard refuses to create the route otherwise.

A token-managed tunnel is configured in the dashboard only. There is no local `config.yml`, and
changes to the route take effect without restarting anything.

#### 16.3.2 Configure and start

In `.env` (next to the settings from [section 4](#4-install)):

```sh
OPENPHOTOS_DOMAIN=photos.example.com
OPENPHOTOS_CLOUDFLARE_TUNNEL_TOKEN=eyJ...          # the token from step 16.3.1
COMPOSE_FILE=compose.yml:deploy/cloudflare/compose.tunnel.yml   # optional, see below
```

Start the stack with both files:

```sh
sudo install -d -o 10001 -g 10001 -m 700 ./keys
docker compose -f compose.yml -f deploy/cloudflare/compose.tunnel.yml up -d --build
docker compose -f compose.yml -f deploy/cloudflare/compose.tunnel.yml ps
docker compose -f compose.yml -f deploy/cloudflare/compose.tunnel.yml logs cloudflared
```

Every later command (`logs`, `ps`, `exec`, `down`, upgrades) needs both `-f` options too.
Without them the proxy comes back with its ports published. The `COMPOSE_FILE` line in `.env`
makes plain `docker compose ...` use both files; with it set, the commands in self-hosting.md work
unchanged. The overlay needs Docker Compose 2.24.4 or later (`docker compose version`).

cloudflared logs `Registered tunnel connection` (usually four times) once it is connected
(**verify on first deploy**). Then open `https://photos.example.com`: the setup wizard, and in it
the **Cloudflare R2** option as in [step 16.2.4](#1624-connect-r2-in-the-setup-wizard).

Check that nothing is published on the host:

```sh
docker compose port proxy 443 || echo "not published"    # prints "not published"
sudo ss -ltnup | grep -E ':(80|443)\b' || echo "nothing on 80/443"
```

#### 16.3.3 What changes, in short

* No inbound ports at all. You can close 80 and 443 in every firewall; SSH stays as it was.
* Cloudflare sees all traffic in plain text ([section 16.7](#167-trust-what-cloudflare-can-see)).
* The settings in [section 16.5](#165-cloudflare-settings-that-must-stay-off) now matter: the host
  name is proxied by Cloudflare.
* Cloudflare's limits apply ([section 16.6](#166-limits)).
* Anyone holding the tunnel token can run your tunnel. Keep `.env` at mode 600. If the token
  leaks, rotate it in the dashboard (the tunnel's **Refresh token**, or delete and recreate the
  tunnel) and update `.env`.

To go back to option A: replace the CNAME with the `A`/`AAAA` records of
[step 16.2.1](#1621-dns-record-dns-only), open the ports, remove `COMPOSE_FILE` from `.env` and run
`docker compose up -d --remove-orphans` (without the overlay). Caddy gets an ACME certificate on
the next start.

**Tested in CI without Cloudflare** (`.github/workflows/cloudflare-overlay.yml`,
`scripts/tunnel_smoke.py`):

* The overlay validates.
* The proxy publishes no host ports and is on the frontend network only.
* cloudflared is pinned, hardened and at its fixed address.
* A stand-in at cloudflared's address connects to `https://proxy:443` as the settings above make
  cloudflared do: SNI = the host name, no certificate check, `CF-Connecting-IP` set. Through it,
  the app answers, setup and sign-in work, an 8 MiB upload part goes through, and `/api/events`
  delivers its heartbeat.
* The auth service and the API record the visitor address from `CF-Connecting-IP`. A different
  container on the frontend network that sends `CF-Connecting-IP` itself is not believed: its own
  address is recorded.

**Verify on first deploy:** the real cloudflared, the dashboard fields above, and Cloudflare's
network.

### 16.4 Option C: Cloudflare's proxy (orange cloud)

Not recommended: it costs what option B costs (Cloudflare sees all traffic in plain text) and
gives nothing option A lacks. It is documented here, with its caveats, for completeness.

1. **DNS:** set the `A`/`AAAA` records of [step 16.2.1](#1621-dns-record-dns-only) to **Proxied**
   (orange cloud).
2. **SSL/TLS > Overview: encryption mode Full (strict).** Never **Flexible** (Cloudflare to your
   host over plain HTTP) or **Full** (no certificate check).
3. **`.env`:** set `OPENPHOTOS_EDGE=cloudflare-proxy`, then run `docker compose up -d proxy`.
   Caddy then trusts `CF-Connecting-IP` only from Cloudflare's published address ranges
   (<https://www.cloudflare.com/ips/>). They are copied into
   [`deploy/edge/cloudflare-proxy.caddy`](../deploy/edge/cloudflare-proxy.caddy) with the date
   they were checked; compare them with that page when you upgrade. A request from any other
   address keeps its own address, whatever headers it sends. Without this setting every user
   would appear to come from a Cloudflare address, so they would share one rate limit and the
   audit log would record Cloudflare's addresses.
4. **Certificates.** Caddy keeps getting its own certificate. HTTP-01 works through the proxy as
   long as Cloudflare forwards port 80 and **Always Use HTTPS** (or a redirect rule) does not
   redirect `/.well-known/acme-challenge/*`. The TLS-ALPN challenge does not work behind the
   proxy. If issuance or renewal fails (`docker compose logs proxy`), use a **Cloudflare Origin
   CA** certificate instead (SSL/TLS > Origin Server > Create Certificate). Only Cloudflare
   trusts it, so the host is then reachable through Cloudflare only. To use it:
   1. Save the certificate as `secrets/origin.pem` and its key as `secrets/origin-key.pem`,
      readable by uid 10002.
   2. Copy `deploy/edge/cloudflare-proxy.caddy` to `secrets/origin-ca.caddy`, and add
      `tls /certs/origin.pem /certs/origin-key.pem` inside its `(edge-site)` snippet.
   3. Add a `compose.override.yml`:
      ```yaml
      services:
        proxy:
          environment:
            OPENPHOTOS_EDGE: origin-ca
          volumes:
            - ./secrets/origin-ca.caddy:/etc/caddy/edge/origin-ca.caddy:ro
            - ./secrets/origin.pem:/certs/origin.pem:ro
            - ./secrets/origin-key.pem:/certs/origin-key.pem:ro
      ```
5. Optionally, in the host firewall, allow ports 80 and 443 from Cloudflare's ranges only.
6. Everything in [section 16.5](#165-cloudflare-settings-that-must-stay-off).

**Tested in CI:** `caddy validate` with the pinned Caddy image checks the `cloudflare-proxy` edge
mode. **Verify on first deploy:** everything that involves Cloudflare's proxy.

### 16.5 Cloudflare settings that must stay off

These apply to host names that Cloudflare proxies (options B and C; a tunnel's public hostname
is proxied). With option A Cloudflare does not touch the traffic, so they have no effect, but keep
them off anyway in case the cloud is turned orange later.

The rule behind the table: **nothing may cache, compress, re-encode or rewrite anything under
`/api/*`**. That includes the map archives (`/api/maps/*.pmtiles`): the map reads them in byte
ranges and needs each `206` response with its `Content-Range` and strong `ETag` exactly as the
server sent it.

| Setting (dashboard) | Why it must stay off |
|---|---|
| **Rocket Loader** (Speed > Optimization) | Rewrites the page's scripts and injects its own. The strict Content-Security-Policy (`script-src 'self'`) blocks it, and the web client breaks |
| **Email Address Obfuscation** (Scrape Shield) | Injects a script into HTML responses; blocked by the CSP |
| **Web Analytics / Real User Monitoring automatic setup** (Analytics & Logs > Web Analytics, "Enable" or automatic injection) | Injects a beacon script that sends page data to a third party; blocked by the CSP, and a third-party request (OpenPhotos itself makes none) |
| **Cache Everything**, or any **Cache Rule** that makes `/api/*` (including `/api/maps/*`) eligible for cache or overrides the Edge TTL | Private media must never be stored at the edge, where another visitor's request could be answered from it. Every `/api/*` response needs a signed-in session |
| **Zaraz**, **Polish**, **Mirage**, **Image Transformations** or other image optimisation on this host | They inject scripts, or re-encode or rewrite responses: photos must arrive byte for byte |
| **Compression Rules** or other response transforms that apply to `/api/*` | Media, video and map ranges must not be compressed: a compressed `206` breaks Range, and the server deliberately sends them uncompressed. Cloudflare's default compression leaves them alone because their content types (images, video, `application/octet-stream`, `application/zip`) are not compressible text (**verify on first deploy**) |

**Why the default cache is safe.** By default Cloudflare caches only responses whose URL ends in
a static file extension (`.jpg`, `.css`, `.js`, ...) and only if the origin's `Cache-Control`
allows it. Photo, thumbnail, video and download URLs have no extension (`/api/assets/<id>/thumb`,
`/api/assets/<id>/original`, `/api/downloads/<token>`) and every one is sent with `Cache-Control:
private` or `no-store`, so the default never caches them. Only the web client's hashed files under
`/assets/` (public, the same for everyone) are cacheable. A "Cache Everything" rule with an edge
TTL that ignores the origin's header is what would break this, so never add one for this host.

The map archives are fine with the default too: `.pmtiles` is not one of Cloudflare's default
cacheable extensions, the responses are `private`, and Range requests for content Cloudflare does
not cache pass through to the origin unchanged, so the server answers each range itself
(**verify on first deploy**: `curl -sI -H 'Range: bytes=0-126' -b '__Host-openphotos.session_token=<value from the browser>'
https://photos.example.com/api/maps/world.pmtiles` should show `206`, `Content-Range: bytes
0-126/...`, no `Content-Encoding`, and `cf-cache-status: DYNAMIC` or `BYPASS`). The tunnel CI test
checks the same through the cloudflared stand-in.

### 16.6 Limits

| Cloudflare limit | OpenPhotos | Result |
|---|---|---|
| Request body size through the proxy: 100 MB on the Free and Pro plans | Uploads are sent in 8 MiB parts (`OPENPHOTOS_UPLOAD_PART_SIZE_BYTES`); every other request body is under 1 MiB | Fine. Huge RAW and TIFF files upload part by part. Keep the part size under 100 MB if you change it |
| Proxy read timeout: 100 seconds without a response | Live updates (`/api/events`) send a heartbeat every 15 seconds; media and ZIP downloads start streaming at once | Fine |
| Large downloads | ZIP downloads and originals stream; they are not cached, so the cacheable-file size limit does not apply | Fine |

These matter only for options B and C. With option A, requests go straight to your host.

### 16.7 Trust: what Cloudflare can see

* **Option A (DNS only + R2):** Cloudflare answers DNS queries for your host name and stores the
  bucket. Everything in the bucket is encrypted on your host before upload (originals,
  thumbnails, database backups), and the keys stay on your host. Browsers connect to your host
  directly over TLS that Caddy terminates. **Cloudflare holds only ciphertext.** It does see
  object sizes and when they are written and read.
* **Options B and C (Tunnel or orange cloud):** Cloudflare terminates the TLS connection from the
  browser, so it sees **every request and response in plain text**: photos and videos as they are
  viewed, uploads, the session cookie, passwords at sign-in, invite and reset links, and the
  recovery kit when it is shown during setup. It re-encrypts traffic to your host. This is how
  Cloudflare's proxy and tunnels work and cannot be configured away. Use B only when ports cannot
  be opened, and do the setup (owner account and recovery kit) before turning it on if you can.

In every option OpenPhotos stays account-gated: there is no public page, media is served only
to signed-in users with access, and nothing is cacheable at the edge
([section 16.5](#165-cloudflare-settings-that-must-stay-off)).

### 16.8 Troubleshooting

| Symptom | Likely cause and fix |
|---|---|
| The wizard says "Enter the account ID" | It must be the 32-character Account ID from the R2 overview page, not your email, the bucket name or a URL |
| Test connection: `connectivity` **Failed**, access denied | The key pair is wrong, the token was deleted or rolled, or it is not scoped to this bucket. Create a new token ([deploy-cloudflare.md, step 5](./deploy-cloudflare.md#5-create-an-r2-api-token)) with **Object Read & Write** on this bucket |
| `connectivity` **Failed**, bucket not found | Bucket name typo, or the wrong jurisdiction: a bucket created in the EU jurisdiction is only reachable at the `.eu.` endpoint. Choose **European Union (EU)** in the form |
| `connectivity` **Failed**, the bucket could not be reached | The VPS cannot reach `*.r2.cloudflarestorage.com` on port 443: check outbound firewall rules and DNS on the host |
| `public_access` **Failed** | The bucket answered an unauthenticated read of the probe object through the S3 endpoint. Check the bucket's settings in the dashboard ([deploy-cloudflare.md, step 4](./deploy-cloudflare.md#4-create-the-r2-bucket)) and test again |
| Uploads fail with `NotImplemented`, `InvalidRequest` or checksum errors | The checksum mode was set to `when_supported` somewhere. Remove `OPENPHOTOS_STORAGE_S3_CHECKSUM_MODE`, or save the bucket again from the wizard |
| `clock_skew` warning | The VPS clock is off; enable NTP (`timedatectl set-ntp true`). Signed requests fail if the clock is more than about 15 minutes off |
| Browser shows a certificate error right after setup | DNS does not point at the VPS yet, the record is proxied (orange) instead of DNS only, or port 80 is closed. `docker compose logs proxy` shows the ACME error |
| Everyone appears with the same address in the audit log, a Cloudflare address | The DNS record is proxied (orange cloud) without `OPENPHOTOS_EDGE=cloudflare-proxy` ([option C](#164-option-c-cloudflares-proxy-orange-cloud)). Set that, or set the record to **DNS only** |
| Option B: the audit log shows `172.31.253.20` (cloudflared) for everyone | The proxy is not in tunnel mode. Start with both `-f` files (or `COMPOSE_FILE`), and keep `OPENPHOTOS_CLOUDFLARED_IP` the same for the proxy and cloudflared (the overlay does both) |
| Option B: `cloudflared` keeps restarting, `Unauthorized` or `invalid token` in its log | `OPENPHOTOS_CLOUDFLARE_TUNNEL_TOKEN` is wrong or was refreshed: copy the token again from the tunnel's page |
| Option B: Cloudflare error 1033 or 502 | 1033: cloudflared is not connected (`docker compose logs cloudflared`). 502: the route's service is not `https://proxy:443`, **No TLS Verify** is off, or the proxy is not healthy (`docker compose ps`) |
| Option B: a blank page for every URL | The **Origin Server Name** or **HTTP Host Header** is not your `OPENPHOTOS_DOMAIN`, so Caddy matches no site |
| Option B: `docker compose up` fails with `invalid IP address` or `Address already in use` for cloudflared | `OPENPHOTOS_CLOUDFLARED_IP` must lie inside `OPENPHOTOS_PROXY_SUBNET` and differ from `OPENPHOTOS_PROXY_IP` |
| Option B: the proxy publishes ports 80 and 443 again after an upgrade | A command ran without the overlay. Put `COMPOSE_FILE=compose.yml:deploy/cloudflare/compose.tunnel.yml` in `.env` |
| `docker compose` rejects `!reset` or `!override` | Compose is older than 2.24.4: upgrade the Docker Compose plugin |
| The proxy does not start: `File to import not found: /etc/caddy/edge/...` | `OPENPHOTOS_EDGE` names a mode that does not exist: use `direct`, `cloudflare-tunnel` or `cloudflare-proxy` (or your own mounted file) |
| The page loads without styles or scripts and the console shows CSP errors | A Cloudflare feature is injecting scripts on a proxied host: turn off the settings in [section 16.5](#165-cloudflare-settings-that-must-stay-off) |

For problems not specific to Cloudflare, see
[section 13](#13-troubleshooting).
