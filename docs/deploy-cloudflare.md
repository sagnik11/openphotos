# Deploying OpenPhotos with Cloudflare

OpenPhotos cannot run on Cloudflare Workers or Pages. It is a Docker Compose stack (Caddy, the
web client, the auth service, the API and the worker with libvips, ffmpeg and LibRaw, and
Postgres) with a master key file on disk, so it needs a machine of its own. "Deploying with
Cloudflare" means:

* a **VPS** (or any Linux host) running the stack from [`compose.yml`](../compose.yml);
* **Cloudflare R2** as the bucket that holds the encrypted photos;
* **Cloudflare DNS** for the host name;
* optionally **Cloudflare Tunnel**, for a host that cannot open ports 80 and 443.

Read [self-hosting.md](./self-hosting.md) as well: this guide covers only what is specific to
Cloudflare and points there for the rest.

## Contents

1. [Which option](#1-which-option)
2. [Option A (recommended): VPS, Cloudflare DNS (DNS only) and R2](#2-option-a-recommended-vps-cloudflare-dns-dns-only-and-r2)
3. [Option B: Cloudflare Tunnel](#3-option-b-cloudflare-tunnel)
4. [Option C: Cloudflare's proxy (orange cloud)](#4-option-c-cloudflares-proxy-orange-cloud)
5. [Cloudflare settings that must stay off](#5-cloudflare-settings-that-must-stay-off)
6. [Limits](#6-limits)
7. [Trust: what Cloudflare can see](#7-trust-what-cloudflare-can-see)
8. [R2 notes](#8-r2-notes)
9. [Troubleshooting](#9-troubleshooting)

Anything marked **verify on first deploy** could not be tested in CI (there is no Cloudflare
account there): check it the first time you go through the step, and tell us if it differs.

## 1. Which option

| | A: DNS only + R2 | B: Tunnel + R2 | C: orange cloud + R2 |
|---|---|---|---|
| Ports 80 and 443 open on the host | yes | **no** | yes |
| Who terminates TLS for browsers | Caddy, on your host | Cloudflare | Cloudflare |
| What Cloudflare sees | DNS queries, and the **encrypted** objects in R2 | **all traffic in plain text**, including photos and session cookies | **all traffic in plain text**, including photos and session cookies |
| How | [section 2](#2-option-a-recommended-vps-cloudflare-dns-dns-only-and-r2), **recommended** | [section 3](#3-option-b-cloudflare-tunnel), overlay `deploy/cloudflare/compose.tunnel.yml` | [section 4](#4-option-c-cloudflares-proxy-orange-cloud), not recommended |

**Use option A** unless your host cannot accept incoming connections on ports 80 and 443 (some
home connections, CGNAT, a locked-down network). Only then use option B. Option C gives nothing
that A does not, and costs what B costs (Cloudflare in the middle of every request); it is
documented for completeness only.

Photos are encrypted by the API on your host before they are written to the bucket, and the keys
never leave your host ([self-hosting.md, section 6](./self-hosting.md#6-secrets-and-the-master-key)).
So with option A Cloudflare stores ciphertext and never sees a photo. With B or C, Cloudflare
decrypts the TLS between browsers and your server, so it sees the photos as they are viewed and
uploaded (see [section 7](#7-trust-what-cloudflare-can-see)).

## 2. Option A (recommended): VPS, Cloudflare DNS (DNS only) and R2

You need: a Cloudflare account with your domain on Cloudflare DNS, a Linux VPS that meets
[self-hosting.md, section 2](./self-hosting.md#2-requirements), and a host name for OpenPhotos,
for example `photos.example.com`.

### 2.1 Create the R2 bucket (private)

1. In the Cloudflare dashboard, open **R2 Object Storage** and choose **Create bucket**.
2. **Name**: for example `openphotos` (lower-case letters, digits and hyphens).
3. **Location**: leave **Automatic**, or pick a location hint near your VPS. If the photos must
   stay in the EU, choose the **European Union (EU)** jurisdiction here: it can only be chosen when
   the bucket is created, and it changes the bucket's address (the wizard asks for it, step 2.6).
4. **Default storage class**: Standard.
5. Create the bucket. On its **Settings** tab, keep it private:
   * **Public Development URL** (r2.dev): **Disabled**. Never enable it.
   * **Custom Domains**: none. Never connect one.

   Either would serve the bucket over a public URL. The objects are encrypted, but a public
   bucket still leaks object names, sizes and timing. The wizard's public-access check reads
   through the S3 endpoint only, so it cannot see an r2.dev URL or a custom domain: these two
   settings are yours to check.
6. Still on **Settings**, under **Object lifecycle rules**: keep (or add) a rule that **aborts
   incomplete multipart uploads after 7 days**, and add no rule that deletes objects. New R2
   buckets have come with such an abort rule; **verify on first deploy**.
7. Leave **Bucket lock rules** empty (OpenPhotos deletes objects when you empty the Trash) and
   **CORS policy** empty (browsers never talk to the bucket; only your server does).

### 2.2 Create an R2 API token for that bucket only

1. On the **R2 Object Storage** overview page, note your **Account ID** (32 characters, 0 to 9
   and a to f). The wizard asks for it.
2. Choose **Manage API tokens** (also labelled "Manage R2 API Tokens"), then **Create API token**
   (an account API token or a user API token both work; an account token is not tied to your own
   login).
3. **Token name**: `openphotos`.
4. **Permissions**: **Object Read & Write**. Not Admin Read & Write: OpenPhotos never creates or
   deletes buckets or changes their settings.
5. **Specify bucket(s)**: **Apply to specific buckets only**, and select the bucket from 2.1.
6. **TTL**: Forever, or a date you will remember to rotate it by. **Client IP address
   filtering**: optionally your VPS's public addresses.
7. Create it, then copy the **Access Key ID** and the **Secret Access Key**. The secret is shown
   once. You type both into the wizard in step 2.6; they are then stored only sealed with your
   master key ([server/README.md, "How credentials are stored"](../server/README.md#how-credentials-are-stored)).

### 2.3 DNS record (DNS only)

In **DNS > Records** of your domain, add:

| Type | Name | Content | Proxy status | TTL |
|---|---|---|---|---|
| `A` | `photos` | your VPS's IPv4 address | **DNS only** (grey cloud) | Auto |
| `AAAA` | `photos` | your VPS's IPv6 address, if it has one | **DNS only** (grey cloud) | Auto |

The cloud icon must be **grey**. An orange cloud puts Cloudflare's proxy in front (option C,
with all its caveats) and is not what this option sets up.

If the zone has **CAA** records, allow Let's Encrypt (`letsencrypt.org`) and ZeroSSL
(`sectigo.com`), the CAs Caddy uses.

### 2.4 Open the firewall

Allow inbound TCP 80 and 443 and UDP 443 (HTTP/3) to the VPS, in your provider's firewall and
on the host (for example `ufw allow 80/tcp`, `ufw allow 443/tcp`, `ufw allow 443/udp`). Port 80
is needed for the certificate challenge and the redirect to HTTPS. Nothing else needs to be open
except SSH for you.

### 2.5 Install and start

On the VPS, follow [self-hosting.md, section 4](./self-hosting.md#4-install). In short:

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

### 2.6 Connect R2 in the setup wizard

Open `https://photos.example.com`. The wizard asks for the setup token (`docker compose logs auth
| grep 'Setup token'` if you left it empty), creates the owner account, shows the recovery kit
(write it down; it is shown once) and asks you to confirm two groups of it. Then, under
**Connect your bucket**:

1. **Provider**: **Cloudflare R2**.
2. **Cloudflare account ID**: from step 2.2. The form checks it is 32 hexadecimal characters.
3. **Jurisdiction**: **Default**, or **European Union (EU)** if you chose the EU jurisdiction in
   step 2.1.
4. **Bucket name**: from step 2.1. Leave **Key prefix** empty unless the bucket is shared.
5. **Access key ID** and **Secret access key**: from step 2.2.
6. **Test connection**, then **Save bucket**.

The form derives the rest: endpoint `https://<account_id>.r2.cloudflarestorage.com` (or
`https://<account_id>.eu.r2.cloudflarestorage.com` for the EU), region `auto`, path-style
addresses, and the checksum mode R2 needs ([section 8](#8-r2-notes)). The generic
**S3-compatible** option still works for R2 if you prefer to type the endpoint yourself.

What the check shows for R2 (**verify on first deploy**): the probe steps (connectivity, write,
read, range read, list, multipart, delete) **OK**; public access **OK** or **Unknown** (an
Object Read & Write token cannot read bucket settings, and the anonymous read of the probe is
refused); versioning and lifecycle **Unknown** for the same reason; **Region and egress costs**
says R2 has no egress fees. Unknown never blocks saving. A **Failed** step does: see
[section 9](#9-troubleshooting).

Then finish [self-hosting.md, section 5](./self-hosting.md#5-first-run) (disk-encryption
acknowledgement, read-only key directory) and set up backups
([section 8 there](./self-hosting.md#8-backups-and-restore)). Database backups go to the same R2
bucket, encrypted.

### 2.7 Configure R2 through the environment instead (optional)

For scripted installs, the bucket can come from `OPENPHOTOS_STORAGE_*` variables on both `api`
and `worker` in a `compose.override.yml` instead of the wizard
([self-hosting.md, section 7](./self-hosting.md#7-the-bucket)). For R2:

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

## 3. Option B: Cloudflare Tunnel

For a host that cannot accept incoming connections on ports 80 and 443. Read
[section 7](#7-trust-what-cloudflare-can-see) first: **Cloudflare terminates TLS and sees all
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

Do steps [2.1 and 2.2](#21-create-the-r2-bucket-private) (the R2 bucket and token) first; the
bucket is the same as in option A. Then:

### 3.1 Create the tunnel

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

### 3.2 Configure and start

In `.env` (next to the settings from [self-hosting.md, section 4](./self-hosting.md#4-install)):

```sh
OPENPHOTOS_DOMAIN=photos.example.com
OPENPHOTOS_CLOUDFLARE_TUNNEL_TOKEN=eyJ...          # the token from step 3.1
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
the **Cloudflare R2** option as in [step 2.6](#26-connect-r2-in-the-setup-wizard).

Check that nothing is published on the host:

```sh
docker compose port proxy 443 || echo "not published"    # prints "not published"
sudo ss -ltnup | grep -E ':(80|443)\b' || echo "nothing on 80/443"
```

### 3.3 What changes, in short

* No inbound ports at all. You can close 80 and 443 in every firewall; SSH stays as it was.
* Cloudflare sees all traffic in plain text ([section 7](#7-trust-what-cloudflare-can-see)).
* The settings in [section 5](#5-cloudflare-settings-that-must-stay-off) now matter: the host
  name is proxied by Cloudflare.
* Cloudflare's limits apply ([section 6](#6-limits)).
* Anyone holding the tunnel token can run your tunnel. Keep `.env` at mode 600. If the token
  leaks, rotate it in the dashboard (the tunnel's **Refresh token**, or delete and recreate the
  tunnel) and update `.env`.

To go back to option A: replace the CNAME with the `A`/`AAAA` records of
[step 2.3](#23-dns-record-dns-only), open the ports, remove `COMPOSE_FILE` from `.env` and run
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

## 4. Option C: Cloudflare's proxy (orange cloud)

Not recommended: it costs what option B costs (Cloudflare sees all traffic in plain text) and
gives nothing option A lacks. It is documented here, with its caveats, for completeness.

1. **DNS:** set the `A`/`AAAA` records of [step 2.3](#23-dns-record-dns-only) to **Proxied**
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
6. Everything in [section 5](#5-cloudflare-settings-that-must-stay-off).

**Tested in CI:** `caddy validate` with the pinned Caddy image checks the `cloudflare-proxy` edge
mode. **Verify on first deploy:** everything that involves Cloudflare's proxy.

## 5. Cloudflare settings that must stay off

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

## 6. Limits

| Cloudflare limit | OpenPhotos | Result |
|---|---|---|
| Request body size through the proxy: 100 MB on the Free and Pro plans | Uploads are sent in 8 MiB parts (`OPENPHOTOS_UPLOAD_PART_SIZE_BYTES`); every other request body is under 1 MiB | Fine. Huge RAW and TIFF files upload part by part. Keep the part size under 100 MB if you change it |
| Proxy read timeout: 100 seconds without a response | Live updates (`/api/events`) send a heartbeat every 15 seconds; media and ZIP downloads start streaming at once | Fine |
| Large downloads | ZIP downloads and originals stream; they are not cached, so the cacheable-file size limit does not apply | Fine |

These matter only for options B and C. With option A, requests go straight to your host.

## 7. Trust: what Cloudflare can see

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
([section 5](#5-cloudflare-settings-that-must-stay-off)).

## 8. R2 notes

* **No egress fees.** R2 has no egress fees, so reading photos back from the bucket does not add
  transfer costs. Storage and requests are billed; check Cloudflare's R2 pricing.
* **Region `auto`.** R2 has no regions in the S3 sense; the wizard sends `auto`. The location
  hint and the jurisdiction are chosen when the bucket is created.
* **Checksums.** Since botocore 1.36, S3 clients add CRC checksums to uploads by default, and R2
  has rejected them. When the endpoint's host name ends in `.r2.cloudflarestorage.com` and no
  checksum mode is set, the server uses `when_required` (checksums only where the S3 API demands
  one), which R2 accepts. Integrity does not depend on these checksums: every photo object is
  encrypted and authenticated, so a damaged object is detected when it is read. To override it,
  set `OPENPHOTOS_STORAGE_S3_CHECKSUM_MODE=when_supported` (environment configuration) or send
  `"checksumMode": "when_supported"` to `PUT /api/admin/storage`. Details:
  [server/README.md, "Checksum note"](../server/README.md#s3-and-s3-compatible-storage).
* **Tested in CI** against a real R2 bucket by the weekly `Storage cloud conformance` workflow,
  when the repository secrets `OPENPHOTOS_CLOUD_R2_ACCOUNT_ID`, `OPENPHOTOS_CLOUD_R2_BUCKET`,
  `OPENPHOTOS_CLOUD_R2_ACCESS_KEY_ID` and `OPENPHOTOS_CLOUD_R2_SECRET_ACCESS_KEY` are set (use a
  separate test bucket and token). Without them it is skipped, and R2 behaviour is **verify on
  first deploy**.

## 9. Troubleshooting

| Symptom | Likely cause and fix |
|---|---|
| The wizard says "Enter the account ID" | It must be the 32-character Account ID from the R2 overview page, not your email, the bucket name or a URL |
| Test connection: `connectivity` **Failed**, access denied | The key pair is wrong, the token was deleted or rolled, or it is not scoped to this bucket. Create a new token (step 2.2) with **Object Read & Write** on this bucket |
| `connectivity` **Failed**, bucket not found | Bucket name typo, or the wrong jurisdiction: a bucket created in the EU jurisdiction is only reachable at the `.eu.` endpoint. Choose **European Union (EU)** in the form |
| `connectivity` **Failed**, the bucket could not be reached | The VPS cannot reach `*.r2.cloudflarestorage.com` on port 443: check outbound firewall rules and DNS on the host |
| `public_access` **Failed** | The bucket answered an unauthenticated read of the probe object through the S3 endpoint. Check the bucket's settings in the dashboard (step 2.1) and test again |
| Uploads fail with `NotImplemented`, `InvalidRequest` or checksum errors | The checksum mode was set to `when_supported` somewhere. Remove `OPENPHOTOS_STORAGE_S3_CHECKSUM_MODE`, or save the bucket again from the wizard |
| `clock_skew` warning | The VPS clock is off; enable NTP (`timedatectl set-ntp true`). Signed requests fail if the clock is more than about 15 minutes off |
| Browser shows a certificate error right after setup | DNS does not point at the VPS yet, the record is proxied (orange) instead of DNS only, or port 80 is closed. `docker compose logs proxy` shows the ACME error |
| Everyone appears with the same address in the audit log, a Cloudflare address | The DNS record is proxied (orange cloud) without `OPENPHOTOS_EDGE=cloudflare-proxy` ([option C](#4-option-c-cloudflares-proxy-orange-cloud)). Set that, or set the record to **DNS only** |
| Option B: the audit log shows `172.31.253.20` (cloudflared) for everyone | The proxy is not in tunnel mode. Start with both `-f` files (or `COMPOSE_FILE`), and keep `OPENPHOTOS_CLOUDFLARED_IP` the same for the proxy and cloudflared (the overlay does both) |
| Option B: `cloudflared` keeps restarting, `Unauthorized` or `invalid token` in its log | `OPENPHOTOS_CLOUDFLARE_TUNNEL_TOKEN` is wrong or was refreshed: copy the token again from the tunnel's page |
| Option B: Cloudflare error 1033 or 502 | 1033: cloudflared is not connected (`docker compose logs cloudflared`). 502: the route's service is not `https://proxy:443`, **No TLS Verify** is off, or the proxy is not healthy (`docker compose ps`) |
| Option B: a blank page for every URL | The **Origin Server Name** or **HTTP Host Header** is not your `OPENPHOTOS_DOMAIN`, so Caddy matches no site |
| Option B: `docker compose up` fails with `invalid IP address` or `Address already in use` for cloudflared | `OPENPHOTOS_CLOUDFLARED_IP` must lie inside `OPENPHOTOS_PROXY_SUBNET` and differ from `OPENPHOTOS_PROXY_IP` |
| Option B: the proxy publishes ports 80 and 443 again after an upgrade | A command ran without the overlay. Put `COMPOSE_FILE=compose.yml:deploy/cloudflare/compose.tunnel.yml` in `.env` |
| `docker compose` rejects `!reset` or `!override` | Compose is older than 2.24.4: upgrade the Docker Compose plugin |
| The proxy does not start: `File to import not found: /etc/caddy/edge/...` | `OPENPHOTOS_EDGE` names a mode that does not exist: use `direct`, `cloudflare-tunnel` or `cloudflare-proxy` (or your own mounted file) |
| The page loads without styles or scripts and the console shows CSP errors | A Cloudflare feature is injecting scripts on a proxied host: turn off the settings in [section 5](#5-cloudflare-settings-that-must-stay-off) |

For problems not specific to Cloudflare, see
[self-hosting.md, section 13](./self-hosting.md#13-troubleshooting).
