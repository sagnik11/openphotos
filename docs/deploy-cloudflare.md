# Deploying OpenPhotos on Cloudflare

This guide runs all of OpenPhotos on your own Cloudflare account. You do not need a server:

* a **Worker** serves the web app and sends every request to the right place, with the same
  security headers as the Compose stack;
* three **Containers** run the auth service, the API and the background worker (thumbnails, RAW,
  video), built from the same Dockerfiles as [`compose.yml`](../compose.yml);
* **PlanetScale Postgres**, created from the Cloudflare dashboard and billed by Cloudflare, holds
  the database;
* an **R2 bucket** (or S3, or Google Cloud Storage) holds your photos, encrypted;
* a **GitHub Actions workflow** builds and deploys everything when you ask it to.

You do everything below in a browser, except one command that needs Docker (step 6). It takes
about an hour the first time, most of it waiting for builds.

Would you rather run your own server and use Cloudflare only for DNS, R2 or a Tunnel? That is
[self-hosting.md, section 16](./self-hosting.md#16-behind-cloudflare-vps).

> [!IMPORTANT]
> **Read this before you start.** On Cloudflare, Cloudflare runs the code that decrypts your
> photos and stores the master key as a secret, so Cloudflare could technically read every
> library on this server. Your bucket stays encrypted: anyone who has only the bucket (including
> a bucket at another provider) sees ciphertext. If that trade-off is not right for you, run your
> own server ([self-hosting.md](./self-hosting.md)). Details: [section 17](#17-trust-what-cloudflare-can-see).
>
> OpenPhotos is pre-release software and the encryption design has not been independently
> reviewed yet. Do not put the only copy of your photos in it.

Anything marked **verify on first deploy** could not be tested without a Cloudflare account: check
it the first time you go through the step, and tell us if it differs. They are collected in
[section 19](#19-verify-on-first-deploy).

## Contents

1. [How it fits together](#1-how-it-fits-together)
2. [Before you start](#2-before-you-start)
3. [Create the database](#3-create-the-database)
4. [Create the R2 bucket](#4-create-the-r2-bucket)
5. [Create an R2 API token](#5-create-an-r2-api-token)
6. [Create the master key](#6-create-the-master-key)
7. [Create a Cloudflare API token](#7-create-a-cloudflare-api-token)
8. [Add the settings to GitHub](#8-add-the-settings-to-github)
9. [First deploy](#9-first-deploy)
10. [Set the Worker's secrets](#10-set-the-workers-secrets)
11. [Your domain](#11-your-domain)
12. [The setup wizard](#12-the-setup-wizard)
13. [Inviting people](#13-inviting-people)
14. [Upgrades](#14-upgrades)
15. [Optional settings](#15-optional-settings)
16. [Costs](#16-costs)
17. [Trust: what Cloudflare can see](#17-trust-what-cloudflare-can-see)
18. [R2 notes](#18-r2-notes)
19. [Verify on first deploy](#19-verify-on-first-deploy)
20. [Troubleshooting](#20-troubleshooting)
21. [What CI tests without a Cloudflare account](#21-what-ci-tests-without-a-cloudflare-account)
22. [Backups and restore](#22-backups-and-restore)
23. [Get your files back without the site](#23-get-your-files-back-without-the-site)
24. [Replace the master key](#24-replace-the-master-key)

## 1. How it fits together

```
browser ──https──> Worker "openphotos" (your domain)
                     │ web app (static files), security headers, size limits, visitor address
                     ├── /api/auth/*  ──> auth container    (basic: Better Auth)       ─┐
                     ├── /api/*       ──> api container     (standard-2: FastAPI)       ├─> PlanetScale Postgres
                     └── (when there is work)    worker container (standard-4: jobs)   ─┘   direct TLS, port 5432
                                              api, worker ──https──> your bucket (R2, S3, GCS)
```

* The code is in [`cloudflare/`](../cloudflare): `wrangler.jsonc` (the Worker's configuration),
  `src/edge.ts` (routing and headers, ported from [`deploy/Caddyfile`](../deploy/Caddyfile)) and
  `src/containers.ts` (the three containers).
* There is one instance of each container. The api and auth containers stop after 45 minutes
  without requests and start again on the next one (that request waits while they start). The
  worker runs only while there is work: an upload starts it within seconds, and it stops after 10
  minutes without a job. A Cron Trigger looks at the job queue in the database every 2 minutes and
  starts the worker for anything that is due, and about once an hour for its regular chores (emptying
  the trash, checking the key copies). `OPENPHOTOS_WORKER_SLEEP=off` keeps it running
  ([section 15](#15-optional-settings)).
* The deploy workflow is [`.github/workflows/deploy-cloudflare.yml`](../.github/workflows/deploy-cloudflare.yml).
  It builds the web app, applies the database migrations, runs `wrangler deploy` (which builds the
  two container images and uploads them to Cloudflare), then runs a smoke test against your site.

## 2. Before you start

You need:

* **A Cloudflare account on the Workers Paid plan.** Containers are not available on the free
  plan. Dashboard: **Workers & Pages > Plans** (or **Compute > Workers > Plans**).
* **A domain on Cloudflare** in the same account (its DNS hosted by Cloudflare), for a host name
  such as `photos.example.com`. The host name must not have a DNS record yet: the deploy creates
  it.
* **Your copy of OpenPhotos on GitHub.** Fork
  [the repository](https://github.com/sagnik11/openphotos) (**Fork** at the top right). In your
  fork, open the **Actions** tab once and enable workflows: GitHub turns them off in new forks.
* **Docker on some computer, once** (step 6): Docker Desktop on Windows or macOS, Docker Engine on
  Linux, or a GitHub Codespace of your fork (which has Docker).
* **A password manager**, or paper, for the recovery kit and the secrets below.

Write the following down as you go; the steps say when to note each:

| Value | From |
|---|---|
| Database connection string | step 3 |
| Cloudflare account ID | step 5 |
| R2 bucket name, access key ID, secret access key | steps 4 and 5 |
| Recovery kit (the master key) | step 6 |
| Cloudflare API token | step 7 |

## 3. Create the database

1. In the Cloudflare dashboard, open **Storage & databases > Postgres & MySQL** and choose
   **Create PlanetScale database** (labels as of this writing; **verify on first deploy**).
2. **Engine**: **Postgres**. **Region**: the one closest to you; the containers run near the
   visitor, but the database stays where you put it, so close to you means faster pages for you.
   (If yours is far away already, see ["Where the server runs"](#where-the-server-runs).)
   **Size**: the smallest one whose **connection limit** is at least **30**. OpenPhotos opens at
   most 28 connections (api 11, worker 11 with its default three job slots, auth 5; each
   with the default pool settings; and one for the daily backup). A deploy
   briefly adds one for the migrations, and so does the Worker's look at the job queue every 2
   minutes. You can resize later, and lower the pools instead
   ([section 15](#15-optional-settings)).
3. Create it, and wait until it shows as ready.
4. Create a password (also called a role or credentials) for OpenPhotos and copy the **connection
   string**. A normal role that owns the database is enough: the migrations need no superuser
   and no extensions. It looks like:

   ```
   postgresql://<user>:<password>@<host>:5432/<database>?sslmode=verify-full
   ```

5. Change it in two places before you save it:
   * **The port must be 5432**, the direct Postgres port. **Not 6432**, PlanetScale's PgBouncer
     pooler: OpenPhotos uses `LISTEN/NOTIFY` for live updates and job wake-ups, and those need a
     direct session. (On 6432 it still works, but warns in its log, falls back to polling and opens
     the library more slowly.)
   * **Start it with `postgresql+psycopg://`** instead of `postgresql://` (the same form as in
     `compose.yml`; the auth service accepts it too).
   * The end must be `?sslmode=verify-full` (encrypted, and the server's certificate and name
     checked; the images bring the certificate authorities). Add it if it is missing; replace
     `sslmode=require` if that is what you got.

   The result, which this guide calls **the database URL**:

   ```
   postgresql+psycopg://<user>:<password>@<host>:5432/<database>?sslmode=verify-full
   ```

## 4. Create the R2 bucket

Using S3 or Google Cloud Storage instead? Create a private bucket and a key with access to it only
([server/README.md, "Minimal permissions"](../server/README.md#minimal-permissions)), skip to
step 6, and choose that provider in the wizard (step 12).

1. In the Cloudflare dashboard, open **R2 Object Storage** and choose **Create bucket**.
2. **Name**: for example `openphotos` (lower-case letters, digits and hyphens).
3. **Location**: leave **Automatic**, or pick a location hint near your database. If the photos
   must stay in the EU, choose the **European Union (EU)** jurisdiction here: it can only be chosen
   when the bucket is created, and it changes the bucket's address (the wizard asks for it).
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
   **CORS policy** empty (browsers never talk to the bucket; only the containers do).

## 5. Create an R2 API token

1. On the **R2 Object Storage** overview page, note your **Account ID** (32 characters, 0 to 9
   and a to f). The wizard and GitHub both need it.
2. Choose **Manage API tokens** (also labelled "Manage R2 API Tokens"), then **Create API token**
   (an account API token or a user API token both work; an account token is not tied to your own
   login).
3. **Token name**: `openphotos`.
4. **Permissions**: **Object Read & Write**. Not Admin Read & Write: OpenPhotos never creates or
   deletes buckets or changes their settings.
5. **Specify bucket(s)**: **Apply to specific buckets only**, and select the bucket from step 4.
6. **TTL**: Forever, or a date you will remember to rotate it by. Leave **Client IP address
   filtering** empty: containers have no fixed address.
7. Create it, then copy the **Access Key ID** and the **Secret Access Key**. The secret is shown
   once. You type both into the wizard in step 12; they are then stored only sealed with your
   master key ([server/README.md, "How credentials are stored"](../server/README.md#how-credentials-are-stored)).

This token is for the bucket only. The deploy token (step 7) is a different one.

## 6. Create the master key

The master key encrypts everything in your bucket. On Cloudflare it is created before the first
deploy, as a **recovery kit** that is the key itself: `OPK1-` followed by 12 groups of 5
letters and digits.

On a computer with Docker, in a copy of your fork:

```sh
git clone https://github.com/<you>/openphotos.git
cd openphotos
docker build -t openphotos-server server
docker run --rm --network none openphotos-server openphotos keys init
```

The last command (offline: it needs no database, bucket or network) prints the key id and
the recovery kit, once. Its last line is
`OPENPHOTOS_MASTER_KEY=OPK1-.....-.....-...`: the part after `=` is the kit, and the value of the
secret in step 10. Nothing is stored anywhere: if you lose the output, run it again and use the
new kit (before the first upload only).

To check a kit you typed or copied without showing it on screen, paste it into:

```sh
docker run --rm -i --network none openphotos-server openphotos keys check --stdin
```

**Keep the kit safe**:

* Save it in a password manager, and also on paper somewhere safe and offline.
* Anyone with the kit and your bucket can decrypt your photos. Do not paste it into chats,
  email, issues or GitHub.
* **Without the kit, nobody can recover your photos**, not you, not Cloudflare, not us. You will
  need it again to move off Cloudflare, to restore, and when the wizard asks you to confirm it.

You add it to Cloudflare in step 10, as the Worker secret `OPENPHOTOS_MASTER_KEY`. It does not go
into GitHub.

(A GitHub Codespace works for this too. The kit is then printed on GitHub's machine: delete the
Codespace afterwards.)

## 7. Create a Cloudflare API token

This token lets the deploy workflow deploy the Worker and containers to your account. Make it as
narrow as the dashboard allows.

1. Dashboard: **My Profile > API Tokens** (or **Manage account > Account API tokens**), **Create
   Token**.
2. Start from the **Edit Cloudflare Workers** template.
3. **Account Resources**: **Include**, your account only. **Zone Resources**: **Include >
   Specific zone**, the domain from step 2 only.
4. Check the permissions include, in addition to what the template has:
   * **Account > Containers > Edit**, if the list has it (it builds and runs the container
     images);
   * **Zone > DNS > Edit** (the deploy creates the DNS record of your host name).

   Remove what the template adds for products OpenPhotos does not use (Workers KV, Pages) if you
   like; it does not need them. The exact set the deploy needs is **verify on first deploy**: if a
   deploy fails with an authentication or permission error, add the permission the error names.
5. **Client IP Address Filtering**: leave empty (GitHub's runners have no fixed address).
   **TTL**: a date you will remember to rotate it by, or none.
6. Create it and copy the token. It is shown once.

## 8. Add the settings to GitHub

In your fork on GitHub: **Settings > Secrets and variables > Actions**.

On the **Secrets** tab, **New repository secret**, one at a time:

| Name | Value |
|---|---|
| `CLOUDFLARE_API_TOKEN` | the token from step 7 |
| `CLOUDFLARE_ACCOUNT_ID` | the account ID from step 5 |
| `OPENPHOTOS_DATABASE_URL` | the database URL from step 3 (`postgresql+psycopg://...:5432/...?sslmode=verify-full`). The workflow runs the migrations with it and copies it to the Worker on every deploy, so this is the one place to change it |

On the **Variables** tab, **New repository variable**:

| Name | Value |
|---|---|
| `OPENPHOTOS_DOMAIN` | your host name, for example `photos.example.com` (no `https://`, no `/`) |
| `OPENPHOTOS_CLOUDFLARE_DEPLOY` | `true` to deploy on every push to `main`. Leave it out to deploy only when you run the workflow by hand |

With the GitHub CLI instead (it asks for each secret's value, so nothing ends up in your shell
history):

```sh
gh secret set CLOUDFLARE_API_TOKEN --repo <you>/openphotos
gh secret set CLOUDFLARE_ACCOUNT_ID --repo <you>/openphotos
gh secret set OPENPHOTOS_DATABASE_URL --repo <you>/openphotos
gh variable set OPENPHOTOS_DOMAIN --repo <you>/openphotos --body photos.example.com
gh variable set OPENPHOTOS_CLOUDFLARE_DEPLOY --repo <you>/openphotos --body true   # optional
```

The master key, the auth secret and the other app secrets do **not** go into GitHub: they are set
on the Worker directly (step 10). Optional variables: [section 15](#15-optional-settings).

Without these settings the deploy workflow does nothing except leave a notice
("Cloudflare deploy skipped"), so a fork that is not set up never deploys anything.

## 9. First deploy

1. In your fork: **Actions > Deploy to Cloudflare > Run workflow** (branch `main`), **Run
   workflow**.
2. The first run takes a while (20 to 40 minutes is normal): it builds the web app and both
   container images, applies the migrations to your database and uploads everything.
3. It ends with a **warning** that says to set the Worker's secrets. That is expected: the Worker
   now exists, so you can give it its secrets (step 10). The site answers, but the app does not
   work until then.

If it fails instead, the failing step's log says why; see [section 20](#20-troubleshooting).

## 10. Set the Worker's secrets

These are settings of the Worker named `openphotos`, which exists after step 9. Cloudflare stores
them encrypted and passes them to the containers; nobody can read them back, not even you.

| Name | Value | Needed |
|---|---|---|
| `OPENPHOTOS_MASTER_KEY` | the recovery kit from step 6 (`OPK1-...`, the part after `OPENPHOTOS_MASTER_KEY=`), exactly as printed. Only the api and worker containers get it, never auth | yes |
| `BETTER_AUTH_SECRET` | at least 32 random characters (a password manager's generator, or `openssl rand -base64 32`). It signs the session cookie: changing it signs everyone out | yes |
| `OPENPHOTOS_SETUP_TOKEN` | 16 to 256 random characters (`openssl rand -hex 24`). The first visitor needs it to create the owner account. Set it: otherwise a token is generated and printed in the auth container's log, which is harder to find | recommended |
| `OPENPHOTOS_SMTP_HOST`, `OPENPHOTOS_SMTP_PORT`, `OPENPHOTOS_SMTP_USER`, `OPENPHOTOS_SMTP_PASSWORD`, `OPENPHOTOS_SMTP_FROM`, `OPENPHOTOS_SMTP_STARTTLS` | for mail: a link for a forgotten password, invites and shares. Cloudflare's own mail service or any other: see [Send mail with Cloudflare](#send-mail-with-cloudflare), which you can do at any time later. Without them OpenPhotos sends no mail and shows the links to pass on yourself | optional |

**In the dashboard:** **Workers & Pages > openphotos > Settings > Variables and Secrets > Add**.
Choose **Type: Secret**, enter the name and the value, repeat for each, then **Deploy** (**verify
on first deploy** that saving there keeps the containers).

**Or with Wrangler** on your computer (Node.js 22 or later), in `cloudflare/` of your copy:

```sh
cd cloudflare
npm ci
npx wrangler login                      # opens the browser once
npx wrangler secret put OPENPHOTOS_MASTER_KEY
npx wrangler secret put BETTER_AUTH_SECRET
npx wrangler secret put OPENPHOTOS_SETUP_TOKEN
```

Each `secret put` asks for the value, so it stays out of your shell history.

Changing a secret later works the same way. The containers pick up the new value on their next
start: the next request (api, auth) or cron run (worker) notices the change and restarts them,
which takes a minute.

Then **run the workflow again** (step 9). This time it ends with the smoke test, which waits for
the containers to start and checks the site. A green run means the site is ready for the wizard.

## 11. Your domain

The workflow attaches `OPENPHOTOS_DOMAIN` to the Worker as a **custom domain**: Cloudflare creates
the DNS record and the certificate itself. Check under **Workers & Pages > openphotos > Settings >
Domains & Routes** that your host name is listed (**verify on first deploy**).

* If the deploy says a DNS record already exists for the host name, delete that record (**DNS >
  Records**) and run the workflow again. Do not create one yourself.
* The Worker's `*.workers.dev` address stays on and redirects to your domain, so there is only one
  address for the app (cookies and passkeys are bound to it).
* The Worker sends `Strict-Transport-Security` itself. Leave the zone's own **HSTS** setting
  (SSL/TLS > Edge Certificates) as it is; if you turn it on, do not add `preload` without reading
  the note in `deploy/Caddyfile`.
* The settings in [self-hosting.md, section 16.5](./self-hosting.md#165-cloudflare-settings-that-must-stay-off)
  apply to this host name too: keep **Rocket Loader**, **Email Address Obfuscation**, automatic
  **Web Analytics** injection and image optimisation off for it. They inject scripts that the
  Content-Security-Policy blocks, or rewrite responses that must arrive byte for byte.

## 12. The setup wizard

Open `https://photos.example.com` (your domain).

1. **Setup token**: the `OPENPHOTOS_SETUP_TOKEN` you set in step 10.
2. **Owner account**: your name, email and a password.
3. **Recovery kit**: because the master key is already set on Cloudflare, the wizard does not
   create one. It shows the key as **managed outside OpenPhotos**, with its key id, and asks you
   to type two groups of the kit you saved in step 6, to check you have it (the "external key"
   mode). To replace the key later, see [section 24](#24-replace-the-master-key).
4. **Storage**: **Connect your bucket**.
   1. **Provider**: **Cloudflare R2** (or S3 or Google Cloud Storage, if you made such a bucket).
   2. **Cloudflare account ID**: from step 5. The form checks it is 32 hexadecimal characters.
   3. **Jurisdiction**: **Default**, or **European Union (EU)** if you chose the EU jurisdiction in
      step 4.
   4. **Bucket name**: from step 4. Leave **Key prefix** empty unless the bucket is shared.
   5. **Access key ID** and **Secret access key**: from step 5.
   6. **Test connection**, then **Save bucket**. Saving also puts a copy of the server's encryption
      keys, locked with your recovery kit, into the bucket (the folders `keys/` and `meta/`). **Never
      delete those**: if the database is ever lost, your photos can only be opened with them and the
      kit. **Admin > Storage** says whether every key has its copy; it should say so right after the
      wizard.

What the check shows for R2 (**verify on first deploy**): the probe steps (connectivity, write,
read, range read, list, multipart, delete) **OK**; public access **OK** or **Unknown** (an
Object Read & Write token cannot read bucket settings, and the anonymous read of the probe is
refused); versioning and lifecycle **Unknown** for the same reason. Unknown never blocks saving. A
**Failed** step does: see [section 20](#20-troubleshooting).

**Verify on first deploy** that the screens match the description above.

Then you land in your empty library. Day-to-day use is in the [user guide](./USER_GUIDE.md).

## 13. Inviting people

As on any OpenPhotos server ([user guide, section 13](./USER_GUIDE.md#13-inviting-people-to-the-server)):
**Users** in the admin area, **Invite someone**, choose a role, **Create invite link**, and send
the link. It works once, for 7 days by default. With [mail set up](#send-mail-with-cloudflare), sharing
an album with a new email address sends the invite by mail.

Everyone you invite should know that the person who runs the server, and on this deployment
Cloudflare too, could technically see their photos ([section 17](#17-trust-what-cloudflare-can-see)).

## 14. Upgrades

1. Bring your fork up to date: on GitHub, **Sync fork > Update branch** on your fork's page.
2. If `OPENPHOTOS_CLOUDFLARE_DEPLOY` is `true`, that push to `main` starts the deploy. Otherwise
   run **Actions > Deploy to Cloudflare > Run workflow**.

Each deploy applies new database migrations first, then deploys the new Worker and images. The
containers restart with the new image on their next request or cron run; a job that is running gets 30
seconds to finish and otherwise starts over. The smoke test waits until all three containers run the
new version, and fails if one does not. Deploys never run at the same time, and a running one is never
cancelled.

* Read the release notes before upgrading. Migrations are not undone by deploying an older
  version: going back means restoring the database ([section 22](#22-backups-and-restore)) as well.
* If **Apply database migrations** fails with `lock timeout`, a table was in use for too long, by a
  backup for example. Nothing was changed: run the deploy again later.
* Deploy when nobody is uploading or downloading: requests in flight while a container restarts
  can fail. The browser retries uploads; a ZIP download that is cut off has to be started again.
* `OPENPHOTOS_RESTART` ([section 15](#15-optional-settings)) restarts all containers without an
  upgrade.

## 15. Optional settings

Repository **variables** (Settings > Secrets and variables > Actions > Variables); they take effect
with the next deploy. Leave one unset to keep the default; a value outside what
[server/README.md](../server/README.md) accepts stops the container that reads it from starting.

| Variable | Default | What it does |
|---|---|---|
| `OPENPHOTOS_CLOUDFLARE_DEPLOY` | unset | `true`: every push to `main` deploys |
| `OPENPHOTOS_MEMBERS_CAN_INVITE` | `false` | Members may share albums with new email addresses (which invites them) |
| `OPENPHOTOS_WORKER_INSTANCE` | `standard-4` | Instance type of the worker container: `standard-1`, `standard-2`, `standard-3` or `standard-4`. Together with how long the worker runs ([section 16](#16-costs)) this is the main cost lever. Smaller types process fewer files at once and have less disk for video (see below) |
| `OPENPHOTOS_WORKER_MAX_CONCURRENCY` | per type: 1, 1, 2, 3 | Photos or videos the worker decodes at once. More needs more memory (up to about 3 GiB each for large RAW files) |
| `OPENPHOTOS_WORKER_SLEEP` | `on` | The worker container stops when there is nothing to do and starts again when there is. `off`: it runs all the time, and the cron restarts it if it stops |
| `OPENPHOTOS_WORKER_IDLE_MINUTES` | `10` | Minutes without a job before the worker stops (1 to 360) |
| `OPENPHOTOS_WORKER_WAKE_MINUTES` | `60` | While nobody uploads, the worker is started for its regular chores at most this often (10 to 1440). They run together in one start. Longer costs less; expired trash and repairs then wait that long |
| `OPENPHOTOS_DB_POOL_SIZE`, `OPENPHOTOS_DB_MAX_OVERFLOW` | `5`, `5` | Database connections of the api and the worker, each (at most the sum; the api adds one for live updates). Lower them if PlanetScale reports too many connections |
| `OPENPHOTOS_AUTH_DB_POOL_MAX` | `5` | Database connections of the auth service |
| `OPENPHOTOS_SERVER_LOCATION` | unset | Where the containers run: `enam` or `wnam` (eastern and western North America), `weur` or `eeur` (the European Union), `apac`, `apac-ne`, `apac-se` or `oc` (a wish only). Unset: wherever Cloudflare starts them, usually near the first visitor. See ["Where the server runs"](#where-the-server-runs) |
| `OPENPHOTOS_RESTART` | unset | Any new value (for example today's date) restarts every container after the next deploy |
| `OPENPHOTOS_TRASH_RETENTION_DAYS` | `30` | Days an item stays in the trash before it is deleted for good (1 to 3650). Lowering it also applies to items already there |
| `OPENPHOTOS_DOWNLOAD_MAX_FILES` | `10000` | Most files in one ZIP download |
| `OPENPHOTOS_DOWNLOAD_LINK_SECONDS` | `300` | How long a ZIP download link can be used to start the download (10 to 3600) |
| `OPENPHOTOS_TILES` | `on` | Deep zoom. `off`: the worker makes no new tile pyramids (existing ones are still served) |
| `OPENPHOTOS_TILES_MIN_LONG_EDGE` | `4096` | Photos with a longer long edge, in pixels, get a tile pyramid (at least 1024) |
| `OPENPHOTOS_TILES_MAX_TILES` | `4096` | Most tiles per photo (16 to 65536) |
| `OPENPHOTOS_TILES_TIMEOUT_SECONDS`, `OPENPHOTOS_TILES_SECONDS_PER_MP` | `120`, `2` | Time limit for one pyramid: the first plus the second for each megapixel. Raise them if very large photos time out on a small worker |
| `OPENPHOTOS_TILES_BACKFILL_BATCH` | `100` | Existing photos queued for tiling at a time, per library |
| `OPENPHOTOS_TILES_BACKFILL_INTERVAL_MINUTES` | `10` | How often that queue is topped up; `0`: existing photos are not tiled |
| `OPENPHOTOS_SMART_SEARCH` | `on` | Finding photos by what they show, computed by your own worker ([design](design/search-and-people.md)). `off`: nothing is computed, stored or downloaded for it, and the app does not show it. You can also switch it in the app |
| `OPENPHOTOS_FACES` | `on` | The same for people: finding faces and grouping them. `off`: no face data is ever made. Everybody can also switch it for their own library in the app |
| `OPENPHOTOS_TEXT` | `on` | Text in photos, so that a search finds the words on signs, screenshots and documents. `on` lets the owner turn it on in the app; **it is off until then**. `off`: it does not exist |
| `OPENPHOTOS_AGENTS` | `on` | Connected apps: people may connect Claude to their own photos, each for themselves ([design](design/connecting-agents.md)). `off`: there is no way in, `/mcp` answers 404. You can also switch it in the app |

**Sizing the worker for RAW and video.** The worker decodes RAW and TIFF files in memory and
writes videos being transcoded to its scratch directory (`/var/lib/openphotos/scratch` on the
container's disk, wiped when it stops). A transcode needs about twice the original's size on disk
(at most 4 GiB more than the original). A video that does not fit gets only its poster, or is
stored as it is with a note that it is too large; it can always be downloaded, and it does not
hold up the photos.
The default, `standard-4` (4 vCPU, 12 GiB memory, 20 GB disk), handles multi-gigabyte videos and
large RAW files three at a time. `standard-3` (2 vCPU, 8 GiB, 16 GB) suits a library of photos with
some short videos; below that, very large files can fail with out-of-memory or out-of-disk errors
in the worker's log. Instance types:
[Containers limits](https://developers.cloudflare.com/containers/platform-details/limits/).

Worker **secrets** (step 10) are changed on the Worker, not here.

### Send mail with Cloudflare

With mail set up, whoever forgets their password (you too) gets a link from **Forgot password?** on the
sign-in page, and shares and invites go out by mail. Without it only you can make reset links, under
**Users**, and nobody can make one for you.

Cloudflare has a mail service, and the plan OpenPhotos runs on (Workers Paid) includes 3,000 mails a
month. You need a domain whose DNS is at Cloudflare; the one from step 11 will do.

1. **Set up the domain for sending.** In the dashboard open **Compute > Email Service > Email Sending**,
   press **Onboard Domain**, choose the domain and press **Done**. Cloudflare adds the DNS records
   itself. They usually work after 5 to 15 minutes, at most after a day.

   > **If you already send mail from this domain** (Google Workspace, Microsoft 365, a newsletter):
   > Cloudflare also adds a DMARC record if the domain has none, and it tells other mail servers to
   > refuse mail from the domain that is not signed properly. Check first that your other mail is set up
   > with SPF or DKIM, or use a domain that sends nothing else.
2. **Make a password for it.** Under **Manage Account > Account API Tokens** press **Create Token**,
   then **Create Custom Token**. Name it `openphotos-mail`, choose the one permission **Email Sending:
   Edit**, and create it. Copy the token: it is shown once. Do not use the token from step 7, which may do
   far more.
3. **Give OpenPhotos the settings**, as in [step 10](#10-set-the-workers-secrets): **Workers & Pages >
   openphotos > Settings > Variables and Secrets > Add**, type **Secret**, for each of these, then
   **Deploy**.

   | Name | Value |
   |---|---|
   | `OPENPHOTOS_SMTP_HOST` | `smtp.mx.cloudflare.net` |
   | `OPENPHOTOS_SMTP_PORT` | `465` |
   | `OPENPHOTOS_SMTP_USER` | `api_token` (exactly this word) |
   | `OPENPHOTOS_SMTP_PASSWORD` | the token from 2 |
   | `OPENPHOTOS_SMTP_FROM` | `OpenPhotos <photos@example.com>`, with your domain. The address need not have a mailbox |

   The containers restart by themselves within a few minutes.
4. **Try it.** Open OpenPhotos, go to **Users**, and press **Send a test mail** under **Email**. It goes
   to your own address, and the page says whether the mail was taken or why not. If the worker was asleep
   it takes a minute or two.

| The test says | What to do |
|---|---|
| This server sends no mail | The host or the sender is missing, or the containers have not restarted yet: wait five minutes |
| The mail server does not answer, or no secure connection | The port must be `465`; Cloudflare has no other |
| The user name or the password was not accepted (535) | The user is the word `api_token`. The token must have **Email Sending: Edit** and belong to the account that has the domain |
| The sender is not accepted (550) | The domain after the `@` in `OPENPHOTOS_SMTP_FROM` is not the one from 1, or its DNS records do not work yet |
| It does not send to your address (550) | On the free Workers plan it sends only to addresses you confirmed. OpenPhotos needs Workers Paid anyway: check that this is the account with the plan |
| Try again later (451 or 421) | New accounts may send only a few mails a day at first. Wait a day, or look under **Email Service** in the dashboard for the limit |
| The mail was taken but does not arrive | Look in the spam folder, then at the sending logs under **Email Service** |

Cloudflare's own pages: [SMTP](https://developers.cloudflare.com/email-service/api/send-emails/smtp/) and
[prices](https://developers.cloudflare.com/email-service/platform/pricing/). Any other mail provider's SMTP
settings work in the same five secrets.

### Where the server runs

Cloudflare starts the containers near whoever opened the site first. The server asks the database
at least twice for every page and picture, so if the database is on another continent, a server
next to the database can be faster although it is further away from you. **Admin > Storage** shows
where the server runs now and how long the database and the bucket take to answer it.

`OPENPHOTOS_SERVER_LOCATION` moves all containers. Set it to the region of the **database**, for
example `enam` for one in Virginia, and deploy. What to expect:

* The site is away for a moment, as at any other update. The old containers stop
  before the new ones start, so there are never two workers. Uploads go on where they were:
  the parts already sent are in the bucket and in the database.
* `enam` and `wnam` keep the containers in North America, `weur` and `eeur` in the European Union.
  Which side of the continent is up to Cloudflare
  ([Container placement](https://developers.cloudflare.com/containers/concepts/placement/)): look
  at **Admin > Storage** afterwards. If it is the far side, a restart (`OPENPHOTOS_RESTART`) may
  bring it closer. For the other places there is only a wish, and the server may run elsewhere.
* The bucket does not move. If it is near you, originals and videos start more slowly, because
  they go to the server first.
* **To go back**, remove the variable and deploy. The server stays at least 5 minutes in one place.
* Before you go back to a version of OpenPhotos that does not know this setting, remove the
  variable and deploy. Wait 10 minutes (the server stays at least 5 in one place, and the worker
  follows within 2), open the site, and check in **Admin > Storage** that the server has moved
  back. Only then go back. The older version does not stop the containers of the other place.

## 16. Costs

Everything is billed by Cloudflare to your account (PlanetScale through Cloudflare's billing). The
parts, and where to read the current prices:

| What | How it is billed | Prices |
|---|---|---|
| Workers Paid plan | A monthly fee that includes an allowance of requests and CPU time | [Workers pricing](https://developers.cloudflare.com/workers/platform/pricing/) |
| Containers | Memory, CPU and disk for the time each container runs (in 10 ms steps), plus data sent out to the internet beyond an allowance. The worker is the largest one and runs only while there is work; the api and auth containers run while in use (and 45 minutes after). How to work it out: below | [Containers pricing](https://developers.cloudflare.com/containers/pricing/) |
| Durable Objects | Requests and duration of the objects in front of the containers | [Durable Objects pricing](https://developers.cloudflare.com/durable-objects/platform/pricing/) |
| PlanetScale Postgres | The database size you chose, and storage | [PlanetScale pricing](https://planetscale.com/pricing) |
| R2 | Storage per GB-month and operations; **no egress fees** | [R2 pricing](https://developers.cloudflare.com/r2/pricing/) |
| Email Service, if you [set it up](#send-mail-with-cloudflare) | 3,000 mails a month are included in Workers Paid, then a price per 1,000. Every request on the "Forgot password?" page also wakes the worker for a moment | [Email Service pricing](https://developers.cloudflare.com/email-service/platform/pricing/) |
| Workers Logs | Log events beyond the plan's allowance | [Workers pricing](https://developers.cloudflare.com/workers/platform/pricing/) |

GitHub Actions minutes for the deploys are free for public repositories; private ones use the
account's included minutes.

**What a container costs.** Memory and disk are billed on the full size of the instance for as long as
it runs, whether it is busy or not. CPU is billed only for what is used. So for each container:

```
memory   hours it ran × 3600 × GiB of memory × price per GiB-second
disk     hours it ran × 3600 × GB of disk    × price per GB-second
CPU      vCPU-seconds used                   × price per vCPU-second
```

The sizes are in [Containers limits](https://developers.cloudflare.com/containers/platform-details/limits/)
(the worker: `OPENPHOTOS_WORKER_INSTANCE`; api: `standard-2`; auth: `basic`), the prices in
[Containers pricing](https://developers.cloudflare.com/containers/pricing/). Add up all three
containers, then subtract the monthly allowance of the Workers Paid plan listed there.

An idle worker costs memory and disk only, and in proportion to its hours: one that runs all the
time runs about 730 hours a month. To find the hours of yours, search the Worker's logs
(**Workers & Pages > openphotos > Logs**) for `worker asleep after`: each time it stops it says for
how many minutes it ran. What to expect:

* **with nobody uploading**, one start per `OPENPHOTOS_WORKER_WAKE_MINUTES`, each for a minute or two;
* **for each batch of photos**, the time to process it and `OPENPHOTOS_WORKER_IDLE_MINUTES` after it.

To see what you are paying: **Manage account > Billing** in the dashboard. To spend less: leave
`OPENPHOTOS_WORKER_SLEEP` on, a smaller worker instance, fewer regular starts
([section 15](#15-optional-settings)), and a PlanetScale size that fits.

## 17. Trust: what Cloudflare can see

* **Cloudflare runs the code that decrypts your photos and holds the master key** as a Worker
  secret. It terminates the TLS connection from every browser, so it sees requests and responses
  in plain text: photos and videos as they are viewed and uploaded, session cookies, passwords at
  sign-in, invite links. It also runs the database. So Cloudflare (or anyone who can make it act)
  could technically read every library on this server. The owner of this project accepted that
  for this deployment ([design decision Q21](./product-plan/11-decisions.md),
  [docs/design/cloudflare-native.md](./design/cloudflare-native.md)).
* **Decrypted files touch Cloudflare's disks.** While the worker processes a video or a large
  original, the decrypted file sits in its scratch directory on the container's temporary disk
  (on a self-hosted server that is memory only). It is removed when the job ends and the disk is
  wiped when the container stops.
* **The bucket stays encrypted.** Originals, thumbnails and database backups are encrypted before
  they are written, so anyone who has only the bucket (another provider, a leaked bucket token)
  sees ciphertext, as on a self-hosted server.
* **Your GitHub account can deploy code** that runs with the key. Protect it with two-factor
  authentication, and keep the deploy token narrow (step 7). The key itself is never in GitHub.
* OpenPhotos stays account-gated: there is no public page, media is served only to signed-in users
  with access, and nothing is cached at Cloudflare's edge (every `/api/*` response is `private` or
  `no-store`).

If you want Cloudflare to hold only ciphertext, run your own server and use R2 with DNS only
([self-hosting.md, section 16.2](./self-hosting.md#162-option-a-recommended-vps-cloudflare-dns-dns-only-and-r2)).

## 18. R2 notes

* **No egress fees.** Reading photos back from R2 adds no transfer costs. Storage and operations
  are billed ([section 16](#16-costs)).
* **Region `auto`.** R2 has no regions in the S3 sense; the wizard sends `auto`. The location
  hint and the jurisdiction are chosen when the bucket is created.
* **Checksums.** Since botocore 1.36, S3 clients add CRC checksums to uploads by default, and R2
  has rejected them. When the endpoint's host name ends in `.r2.cloudflarestorage.com` and no
  checksum mode is set, the server uses `when_required` (checksums only where the S3 API demands
  one), which R2 accepts. Integrity does not depend on these checksums: every photo object is
  encrypted and authenticated, so a damaged object is detected when it is read. To override it,
  send `"checksumMode": "when_supported"` to `PUT /api/admin/storage`. Details:
  [server/README.md, "Checksum note"](../server/README.md#s3-and-s3-compatible-storage).
* **Tested in CI** against a real R2 bucket by the weekly `Storage cloud conformance` workflow,
  when the repository secrets `OPENPHOTOS_CLOUD_R2_ACCOUNT_ID`, `OPENPHOTOS_CLOUD_R2_BUCKET`,
  `OPENPHOTOS_CLOUD_R2_ACCESS_KEY_ID` and `OPENPHOTOS_CLOUD_R2_SECRET_ACCESS_KEY` are set (use a
  separate test bucket and token). Without them it is skipped, and R2 behaviour is **verify on
  first deploy**.

## 19. Verify on first deploy

None of this can be tested without a Cloudflare account. The smoke test at the end of each deploy
checks what it can (marked *smoke*); check the rest by hand once, and open an issue if something
differs.

1. **The deploy token's permissions** are enough to build and push the images, create the
   containers and attach the custom domain (step 7).
2. **The container images** build for Cloudflare's platform and fit its image and disk limits
   (the server image is 1 to 2 GB).
3. **Migrations reach PlanetScale** with `sslmode=verify-full` on port 5432, with the role
   PlanetScale gives you (step 3).
4. **The api and auth containers answer** with the version just deployed: `/api/health` and
   `/api/auth/health` (*smoke*). The headers `x-openphotos-version` (the Worker) and
   `x-openphotos-service-version` (in front of the container) are equal. The
   first request after an idle period waits while the container starts; note how long.
5. **Security headers** on `/`, a hashed asset and `/api/health` match the Compose stack
   (*smoke*). In the browser's console there are no CSP errors (zone features off, step 11).
6. **The worker container starts, sleeps and wakes.**
   * After a deploy `/api/health/worker` says `ok` with `"lookout":"ok"` (*smoke*). `ok` means that
     this version's worker has been up and healthy; `lookout` that the Worker can read the job queue in
     PlanetScale (a direct connection from a Worker, which PlanetScale documents only through
     Hyperdrive).
   * Leave the app alone for 15 minutes: the state becomes `asleep`, and the Containers page shows no
     running worker instance. It starts about once an hour and stops again after a minute or two.
   * While it is `asleep`, upload a photo: the state turns to `starting` or `running` within seconds,
     and the thumbnail appears after the container's start (note how long that takes).
   * Look for `worker asleep after` in the logs the next day and add up the minutes.
7. **Live updates**: an event stream stays open through Worker, Durable Object and container with
   heartbeats (*smoke*, 3 minutes, with the test account below). For longer:
   `SMOKE_SSE_SECONDS=330 node cloudflare/scripts/smoke.mjs https://photos.example.com` with the
   test account's variables set. Then, with two browser tabs open, upload in one: the other shows
   the photo without reloading (that is `LISTEN/NOTIFY` over the direct connection).
8. **A long ZIP download finishes**: download a few gigabytes over a slow (or throttled)
   connection, so that it takes well over 15 minutes, and check that the archive opens. CI shows
   that the Worker and the Durable Object stream it without buffering; how long Cloudflare lets one
   response run is only documented in general terms. A second run over 45 minutes, with every other
   OpenPhotos tab closed, checks that the api container's idle stop does not cut it off.
9. **Uploads and downloads** come back byte for byte (*smoke*, 20 MiB). For a large original:
   `SMOKE_UPLOAD_MIB=1100` by hand. Then a real RAW file and a video get thumbnails, and the video
   plays.
10. **Map tiles**: the map view loads, and a range request is answered untouched:
    `curl -sI -H 'Range: bytes=0-126' -b '__Host-openphotos.session_token=<value from the browser>' https://photos.example.com/api/maps/world.pmtiles`
    shows `206`, `Content-Range: bytes 0-126/...` and no `Content-Encoding`.
11. **Visitor addresses**: the admin audit log shows your own address, not a Cloudflare one.
12. **Secrets**: changing a secret on the Worker restarts the containers with it (step 10), in the
    dashboard and with Wrangler.
13. **The `workers.dev` address** redirects to your domain (*smoke* checks `http://` redirects).
14. **Logs**: the Worker's and the containers' logs show under **Workers & Pages > openphotos**
    (Logs, and the Containers page).
15. **The first database backup**: a few minutes after a deploy (or within about an hour of connecting
    the bucket in the wizard), **Admin > Storage** shows a last good backup, and the bucket has an object under
    `backups/`. Then try a restore once ([section 22](#22-backups-and-restore)).
16. **Mail**, if you set it up: the test mail arrives, and so does the one from **Forgot password?** while
    `/api/health/worker` says `asleep`. CI sends to a mail server of its own, never to Cloudflare's.
17. The dashboard labels in steps 2 to 7 and 10, and under "Send mail with Cloudflare".

**The smoke test's test account.** The smoke checks in items 7 and 9 need an account: invite a
**member** made only for this (never the owner), sign up with it, then add the repository secrets
`OPENPHOTOS_SMOKE_EMAIL` and `OPENPHOTOS_SMOKE_PASSWORD`. The test uploads a file to that account,
downloads it and deletes it again (trash, then purge).

## 20. Troubleshooting

**Where the logs are:** the workflow run's log in GitHub (each step); **Workers & Pages >
openphotos > Logs** in the dashboard for the Worker; the Containers page there for the auth, api
and worker containers (**verify on first deploy**).

| Symptom | Likely cause and fix |
|---|---|
| The workflow shows "Cloudflare deploy skipped" | A secret or variable from step 8 is missing; the notice names it. Names are case-sensitive |
| "OPENPHOTOS_DOMAIN must be a host name" | Set the variable to `photos.example.com`, without `https://` or a trailing `/` |
| Migrations fail: `password authentication failed` | The database URL's user or password is wrong: create a new password in PlanetScale and update the GitHub secret |
| Migrations fail: connection timed out or refused | Port 6432 or a wrong host: use the direct host and port **5432** (step 3) |
| Migrations fail with a certificate error | `sslmode=verify-full` checks the server's name: the host in the URL must be the one PlanetScale gave you, not an IP address or an alias. The images bring the certificate authorities; if it still fails, open an issue with the full error |
| Live updates only every 15 seconds, and the api log warns about port 6432 | The database URL uses the pooler: change the port to **5432** in the GitHub secret and deploy again |
| `wrangler deploy`: `Authentication error`, code 10000, or a permission error | The API token lacks a permission (step 7): add the one the error names, or recreate the token from the template |
| `wrangler deploy`: containers are not available, or a plan error | The account is not on **Workers Paid** (step 2) |
| `wrangler deploy`: a DNS record already exists, or the zone was not found | Delete the existing record for the host name; the domain must be in the same Cloudflare account as the token (step 11) |
| The run ends with "Set the Worker's secrets" | Step 10, then run the workflow again |
| `/api/...` answers 503 and the Worker's log says `not configured: set ...` | The secrets it names are missing on the Worker (step 10) |
| The first request after a while takes a long time, or answers 503 with `Retry-After` | The api or auth container is starting (after 45 idle minutes, a deploy or a secret change). The browser retries; it should answer within a minute or two |
| `/api/health/worker` says `fail` | It should be running and is not (`asleep` is fine and says `ok`). After a deploy, wait for the next 2-minute cron run. If it stays, it is not configured: the Worker's log says `worker not started: set ...`. Otherwise the worker's own log shows why it stopped |
| `/api/health/worker` says `"lookout":"failing"`, or the Worker's log says `could not read the job queue` | The Worker cannot connect to the database (the containers may still be able to). Uploads still start the worker, and it runs once an hour, but a retry may wait that long. The log line has the reason. A certificate from a private authority is not supported here. Until it works, set `OPENPHOTOS_WORKER_SLEEP=off` and deploy |
| The smoke test says that a container `still runs version ...` | The deploy went through, but the old container is still in place. Run the workflow again; if it stays, open an issue with the message |
| New photos show "Processing" for a minute or two | The worker was asleep and its container is starting. If that bothers you, raise `OPENPHOTOS_WORKER_IDLE_MINUTES` or set `OPENPHOTOS_WORKER_SLEEP=off` ([section 16](#16-costs)) |
| `/api/health` answers 503 `key_error` | `OPENPHOTOS_MASTER_KEY` is not the kit this server was set up with, or was mistyped: check it with `openphotos keys check --stdin` (step 6) and set it again exactly as printed (`OPK1-` and 12 groups of 5). If PlanetScale restored an older copy of the database after you replaced the master key, use **Repair from the bucket** on that page ([section 24](#24-replace-the-master-key)) |
| Sign-in answers 403 `INVALID_ORIGIN` or similar | Open the app at `https://<OPENPHOTOS_DOMAIN>` exactly. If you changed the domain, run the workflow again so the Worker gets the new address |
| A reset link, an invite or a share does not arrive by mail | **Users > Send a test mail** says why; the table under [Send mail with Cloudflare](#send-mail-with-cloudflare) says what to do |
| Everyone was signed out after a change | `BETTER_AUTH_SECRET` changed. Expected; sign in again |
| The page loads without styles or scripts and the console shows CSP errors | A zone feature injects scripts: turn off Rocket Loader, Email Address Obfuscation and automatic Web Analytics for the host (step 11) |
| Uploads fail with 413 | An upload part over 16 MiB (the server's default part size is 8 MiB) |
| The map stays empty, or tiles fail with range errors | A Compression Rule or other transform applies to `/api/maps/*`: remove it ([self-hosting.md, section 16.5](./self-hosting.md#165-cloudflare-settings-that-must-stay-off)) |
| Live updates stop; the page catches up only every 15 seconds | The event stream was cut and the app fell back to polling. Nothing is lost; please report how long streams last (section 19, item 7) |
| Thumbnails for large RAW files or videos never appear; the worker log shows out-of-memory or no space left | The worker's instance is too small for the file: `OPENPHOTOS_WORKER_INSTANCE=standard-4` ([section 15](#15-optional-settings)) |
| PlanetScale reports too many connections | OpenPhotos needs up to 28 (step 3). Lower `OPENPHOTOS_DB_POOL_SIZE`, `OPENPHOTOS_DB_MAX_OVERFLOW` and `OPENPHOTOS_AUTH_DB_POOL_MAX`, or choose a size with a higher connection limit |
| The wizard says "Enter the account ID" | It must be the 32-character Account ID from the R2 overview page, not your email, the bucket name or a URL |
| Test connection: `connectivity` **Failed**, access denied | The key pair is wrong, the token was deleted or rolled, or it is not scoped to this bucket. Create a new token (step 5) with **Object Read & Write** on this bucket |
| `connectivity` **Failed**, bucket not found | Bucket name typo, or the wrong jurisdiction: a bucket created in the EU jurisdiction is only reachable at the `.eu.` endpoint. Choose **European Union (EU)** in the form |
| Save bucket: "copies of your encryption keys could not be stored" | The bucket stopped answering or refused a write between the test and saving. Nothing was saved: press **Save bucket** again |
| Save bucket: "Another OpenPhotos server already uses this bucket" | The bucket holds the `meta/instance.json` of another installation, or of an earlier try with another database. Use a new bucket or a **Key prefix**. Empty the old one only if you are sure no photo in it is needed |
| **Admin > Storage** says keys have no confirmed copy in the bucket | Press **Recheck**. If it stays, the worker's or api's log names the reason. Uploads wait until the key they need is stored |
| **Admin > Storage** says the last database backup failed | The line under it says why. The server tries again every hour. If your PostgreSQL version is not supported yet, update OpenPhotos; PlanetScale's own backups go on meanwhile ([section 22](#22-backups-and-restore)) |
| **Admin > Storage** shows "Files without a photo" | The bucket has originals that the database does not know. They are never deleted. **Bring them back** there makes them photos again; [section 22](#22-backups-and-restore) has a better way if there is a backup. A few can also be left over from uploads that were cut off |
| `public_access` **Failed** | The bucket answered an unauthenticated read of the probe object through the S3 endpoint. Check the bucket's settings (step 4) and test again |
| Uploads fail with `NotImplemented`, `InvalidRequest` or checksum errors | The checksum mode was set to `when_supported`: save the bucket again from the wizard |

For problems that are not specific to Cloudflare, see
[self-hosting.md, section 13](./self-hosting.md#13-troubleshooting).

## 21. What CI tests without a Cloudflare account

The `Cloudflare Worker` workflow ([`.github/workflows/cloudflare-worker.yml`](../.github/workflows/cloudflare-worker.yml))
runs on every change to `cloudflare/`, the Caddyfile or the web client:

* type checks, lint, and unit tests of the Worker in Cloudflare's own runtime (workerd, through
  `@cloudflare/vitest-plugin`) with fake containers: routing (including `/api/auth/*` to auth and
  the blocked `/api/internal/*`), the security headers and CSP, body size limits per route,
  hop-by-hop and spoofed forwarding headers, the visitor address from `CF-Connecting-IP`, cache
  headers for hashed assets and `index.html`, the client-side route fallback, Range requests and
  no transformation for `/api/maps/*.pmtiles`, unbuffered event streams, streamed uploads and
  downloads, the container settings and the cron;
* a **parity test**: the Compose stack's Caddy (`deploy/web/Dockerfile`, `OPENPHOTOS_EDGE=direct`)
  and the Worker answer the same requests (`/`, a client-side route, a hashed asset, `/api/health`,
  `/api/auth/health`, a map range, `/api/internal/*`) with the same status and security headers;
* `scripts/check-csp.mjs` checks that the CSP is identical in the Caddyfile, the Worker, Vite and
  `index.html`;
* `wrangler deploy --dry-run` validates `wrangler.jsonc` and bundles the Worker.

Everything with Cloudflare's network, the containers and PlanetScale is in
[section 19](#19-verify-on-first-deploy).

## 22. Backups and restore

**What is backed up, and by whom:**

| What | Where it is | Survives losing the database? |
|---|---|---|
| Photos, videos, thumbnails | R2, encrypted. There is one copy: R2 stores it redundantly, but nothing protects it if the bucket is emptied or deleted | Yes |
| Library keys | R2 (`keys/`, `meta/`), locked with your recovery kit | Yes |
| The database: accounts, albums, tags, dates, places | PlanetScale, and an encrypted copy in R2 (`backups/`) that the worker makes every day, and sooner after larger changes. The copies of the last week, one for each of 14 days and 8 weekly ones are kept | Yes, as of the last backup |
| The recovery kit | Only where you put it (step 6) | - |

PlanetScale makes backups of its own as well, but they are short-lived and gone if the database or the
account is deleted. The copies in R2 do not depend on PlanetScale.

**Do not restore the database in PlanetScale.** Use the steps below instead. PlanetScale would put an
older copy back without OpenPhotos knowing. Photos uploaded after that copy would not be shown any more,
and photos you took out of the trash since would be in the trash again. If it has happened:

* The originals are still in the bucket. OpenPhotos never deletes an original that the database does not
  know, and **Admin > Storage** says how many there are (it looks once a week).
* Look through the **Trash** and take out what you want to keep. OpenPhotos normally notices the older copy
  and deletes nothing from the Trash by itself until you press **The Trash is in order** in **Admin >
  Storage**. It cannot notice a copy that is newer than the last backup in R2, so do look.
* To get the missing photos back with their albums and dates, restore the newest backup **from before**
  PlanetScale's restore into a new database, as below with `--backup <id>`. **Admin > Storage** names it when
  there is one. Not simply the newest: backups made since do not know the missing photos either.
* What was uploaded after that backup is not in it. Those photos can come back the simple way, next.
* **The simple way:** press **Bring them back** in **Admin > Storage**. OpenPhotos puts each photo back into the
  library of the person who uploaded it, in an album "Recovered on <date>". Their names, albums, favorites,
  captions and corrected dates are lost, and some photos may come back that somebody had moved to the Trash.
  Files stored in the last two days are left for later: start it again then. It runs in the worker, reads
  every file once, and goes on by itself after a deploy. If the worker was cut off, that can take about an hour.

The worker makes a backup when a day has passed since the last one. It makes one sooner when at least 25
photos or albums are new or changed since then, nothing has changed for 30 minutes, and the last backup is
at least 6 hours old. So a large upload with its albums, favorites and dates is backed up the same day.

It looks once per wake-up, so a sleeping worker makes the backup within about an hour of the time it is due,
and does not go to sleep before it is done. It is not woken more often for this. The sooner backups cost only
the time they take, seconds to a minute of the worker, at most three times a day more
([section 16](#16-costs)). One that a deploy cuts off does not count and is made again.

**Admin > Storage** shows the last good backup, how many photos were added since, and why the last try failed
if it did.

### Restore from any computer

You need Docker, your recovery kit, and access to the Cloudflare dashboard. Nothing here runs on
Cloudflare, so it also works when the site is down.

1. Build the image from your copy of the fork, as in step 6: `docker build -t openphotos-server server`.
2. Create a **new, empty** database (step 3), with the same PostgreSQL version as before (18 unless you
   chose another) or a newer one that OpenPhotos supports (16, 17 and 18). A backup cannot go back to an
   older version. Do not empty the old database while you may still need it.
3. Create a new R2 API token (step 5) if you did not keep the old one's secret.
4. Write a file `restore.env` with a text editor, one value per line and without quotes:

   ```
   OPENPHOTOS_DATABASE_URL=postgresql+psycopg://<user>:<password>@<host>:5432/<database>?sslmode=verify-full
   OPENPHOTOS_MASTER_KEY=OPK1-...
   OPENPHOTOS_STORAGE_PROVIDER=s3
   OPENPHOTOS_STORAGE_S3_BUCKET=<bucket>
   OPENPHOTOS_STORAGE_S3_ENDPOINT_URL=https://<account id>.r2.cloudflarestorage.com
   OPENPHOTOS_STORAGE_S3_REGION=auto
   OPENPHOTOS_STORAGE_S3_PATH_STYLE=true
   OPENPHOTOS_STORAGE_S3_ACCESS_KEY_ID=<access key id>
   OPENPHOTOS_STORAGE_S3_SECRET_ACCESS_KEY=<secret access key>
   ```

   The database URL is the **new** database's. For a bucket in the EU jurisdiction the endpoint
   is `https://<account id>.eu.r2.cloudflarestorage.com`. If you set a key prefix in the wizard, add
   `OPENPHOTOS_STORAGE_S3_PREFIX=<prefix>`. This file can open everything: keep it to yourself.
5. List the backups, newest first (id, size, time):

   ```sh
   docker run --rm --env-file restore.env openphotos-server openphotos backup list --bucket
   ```

6. Restore the newest one, or another with `--backup <id>`:

   ```sh
   docker run --rm --env-file restore.env openphotos-server openphotos backup restore
   ```

   It refuses a database that is not empty, and changes nothing if the backup is damaged. At the end
   it prints `key status: ready`.
7. Put the new database URL into the GitHub secret `OPENPHOTOS_DATABASE_URL` (step 8) and run the
   deploy workflow. It applies newer migrations and moves the site to the new database.
8. Delete `restore.env`.

Everything is as it was when the backup was made. Photos uploaded after it are still in the bucket, but the
site does not show them; it never deletes them. If you still have the original files, upload them again: then
they keep their names. If not, press **Bring them back** in **Admin > Storage**, which lists them within a week.

To practise, do steps 1 to 6 with a scratch database and stop there: the live site is not touched.

## 23. Get your files back without the site

This downloads every original photo and video to a folder on your computer, decrypted, with its real name
and date. It works when the site, the database and your Cloudflare deployment are gone: all it needs is
the R2 bucket and your recovery kit. To get the site itself back, see [section 22](#22-backups-and-restore).

It never changes or deletes anything in the bucket, so you can also try it while the site is running.

You need:

* a Windows, macOS or Linux computer with [Docker](https://docs.docker.com/get-started/get-docker/)
  installed and running;
* enough free disk space for all your originals (the R2 dashboard shows the size of the bucket; the
  originals are most of it);
* your recovery kit (it starts with `OPK1-`);
* access to the Cloudflare dashboard, or an R2 API token you kept.

**Steps:**

1. Build the image from your copy of the fork, as in step 6: `docker build -t openphotos-server server`.
2. In the Cloudflare dashboard, create an R2 API token as in step 5, but with the permission **Object Read
   only**. That is enough here.
3. Open a terminal (on Windows: **PowerShell**) and go to the disk that has the space, for example
   `cd D:\` or `cd ~`.
4. With a text editor, make a file `recover.env` there, one value per line and without quotes:

   ```
   OPENPHOTOS_STORAGE_PROVIDER=s3
   OPENPHOTOS_STORAGE_S3_BUCKET=<bucket>
   OPENPHOTOS_STORAGE_S3_ENDPOINT_URL=https://<account id>.r2.cloudflarestorage.com
   OPENPHOTOS_STORAGE_S3_REGION=auto
   OPENPHOTOS_STORAGE_S3_PATH_STYLE=true
   OPENPHOTOS_STORAGE_S3_ACCESS_KEY_ID=<access key id>
   OPENPHOTOS_STORAGE_S3_SECRET_ACCESS_KEY=<secret access key>
   ```

   For a bucket in the EU jurisdiction the endpoint is
   `https://<account id>.eu.r2.cloudflarestorage.com`. If you set a key prefix in the wizard, add
   `OPENPHOTOS_STORAGE_S3_PREFIX=<prefix>`. Do not put the recovery kit in this file.
5. Make an empty folder for the photos:

   ```sh
   mkdir recovered
   ```

6. Start the recovery. **On Windows and macOS:**

   ```sh
   docker run --rm -it --env-file recover.env -v "${PWD}/recovered:/recovered" openphotos-server openphotos recover --out /recovered
   ```

   **On Linux** (the files then belong to you):

   ```sh
   docker run --rm -it --user "$(id -u):$(id -g)" --env-file recover.env -v "${PWD}/recovered:/recovered" openphotos-server openphotos recover --out /recovered
   ```

7. It asks for the recovery kit. Type or paste it and press Enter. You see nothing while you type; that is
   on purpose.
8. Wait. It shows how far it is every few seconds. A large library takes hours. You can stop it with
   Ctrl+C, and it does not matter if the internet connection breaks or the computer restarts: **run the
   same command again, and it goes on where it stopped.**
9. Read the last lines. They say which backup the names came from, how many files were recovered, and
   whether anything is missing. The same is in `recovered/RECOVERY-REPORT.txt`, with the name of every
   file that could not be recovered and the reason.
10. Delete `recover.env`, and delete the API token in the Cloudflare dashboard. The recovered files are
    not encrypted any more, so keep the folder somewhere safe.

**What you get:** a folder for each person, and in it `photos/2024-07/IMG_1234.JPG` and so on, by the month
the photo was taken. Next to each file are its details (`.json`, and `.xmp` for other photo programs), and
albums are lists in `albums/`. This is the same layout as an export. What was in the trash is in the
folder `trash/`.

Without a database backup there are only the files, in a folder for each library: no details, no albums,
and what was in the trash, or deleted shortly before, is among the other photos.

| It says | What it means |
|---|---|
| `Names, dates and albums come from the database backup of ...` | The best case. Photos uploaded after that time are there too, but are named by their content, like `3f2a9c0d11e84b7a.jpg` |
| `Names and albums are not restored: there is no database backup in the bucket` | You still get every file, sorted by the date the camera noted in it. Names and albums were only in the database. Nobody can tell whether files are missing |
| `NOT RECOVERED: 2 files` | These are missing from the bucket or damaged. The report names them. Everything else is fine |
| `error (master_key_mismatch)` | The kit is for another OpenPhotos server, or an old one from before the master key was changed |
| `error (no_keys_in_bucket)` | Usually the bucket name, the endpoint or the prefix in `recover.env` is wrong |
| `error (access_denied)` | R2 refuses the token: check the two keys, and that the token covers this bucket |
| `error (output_not_writable)` | On Linux, use the second command |

When it is done, the command exits with 0 if nothing is missing. It exits with 1 if something is, or if there are
backups but none of them can be read, and with 2 if it had to stop before the end. Many files at once on a fast connection: add `--jobs 8` (the default is 4).

## 24. Replace the master key

Do this if a copy of your recovery kit is missing, or if someone may have seen it. No photo is
uploaded again, and people can go on using the site. It takes about ten minutes, most of it waiting
for containers to restart. Have the old kit at hand until you are done: **both kits work until step 6.**

**Settings > Keys** (the link is on **Account**) shows the same steps, says which one is next, and
shows which key the server and the worker were started with. If anything is not ready it refuses, and nothing
is deleted.

1. **Make the new key** on your own computer, as in [step 6](#6-create-the-master-key):

   ```sh
   docker run --rm --network none openphotos-server openphotos keys init
   ```

   Save the kit it prints the same way as the first one, and write "new" on it. Do **not** change the
   secret `OPENPHOTOS_MASTER_KEY` yet.
2. **Add it as a second secret.** In the dashboard: **Workers & Pages**, your Worker, **Settings**,
   **Variables and Secrets**, **Add**, type **Secret**, name `OPENPHOTOS_MASTER_KEY_NEXT`, value the new
   kit (the part after `=`). Press **Deploy**. Or, in `cloudflare/`:

   ```sh
   npx wrangler secret put OPENPHOTOS_MASTER_KEY_NEXT
   ```

   A secret reaches the containers when they restart, and the Worker does that by itself: the server
   at the next request, the worker within a few minutes. An upload that is cut off goes on by itself.
3. In **Settings > Keys**, press **Check again** until it shows the ID of the new key and does not
   say that the worker is missing. Compare the ID with the new kit. Then press **It is the same ID**.
4. **Type two groups of the new kit** and press **Use the new key**. The server puts copies of your
   keys under the new master key into the bucket, reads them back, and then uses the new key.
5. **Make it the main secret**: set `OPENPHOTOS_MASTER_KEY` to the new kit, and delete
   `OPENPHOTOS_MASTER_KEY_NEXT`. The order does not matter. If you mistype one, the site says that its
   key does not fit, and shows the ID of the key it needs. Nothing is lost: set the secret again.
6. When **Settings > Keys** says that the server and the worker both run with the new key alone, press
   **Finish**. From then on only the new kit works, also for the database backups made before. Destroy the old
   kit.

To stop before step 4, press **Cancel the rotation** and delete `OPENPHOTOS_MASTER_KEY_NEXT`. After step 4,
finish it, then start another one if you want a different key.

**If someone may have copied the kit**, this alone is not enough. The kit is of use only together with
your bucket, so also replace the R2 API token (step 5) if they may have it. Someone who had both may have
copied photos, or the keys of a library. Those keys, and the key of the database backups (the system key),
stay the same.

**If PlanetScale restores an older copy of the database** from before you replaced the key, the site
says that the key does not fit. Give the server the new kit (the bucket uses it), open the site, press
**Repair from the bucket**, sign in as the owner, and enter the bucket's access keys again. The keys are read from the
bucket, and nothing in it changes. Photos uploaded after that copy was made are not in that database:
they stay in the bucket, and [section 23](#23-get-your-files-back-without-the-site) gets them out.
