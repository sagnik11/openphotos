# Security model (threat model, lite)

Status: Phase 1 baseline (OP-021), plus album sharing (SHR-5). This page summarizes who is trusted with what in a deployed
instance and where the known gaps are. The encryption design has its own, detailed attacker
table ([encryption.md section 3](./encryption.md)); deployment details are in
[docs/self-hosting.md](../self-hosting.md). Report vulnerabilities as described in
[SECURITY.md](../../SECURITY.md).

## 1. Scope and assumptions

* One instance serves one household: a few accounts that trust the operator (03 section 7). It is
  not a multi-tenant service.
* The operator controls the host, Docker, `.env`, the key file and the bucket account. Anyone with
  Docker access on the host is equivalent to root and to the operator.
* The production stack is `compose.yml` behind its own Caddy proxy. Other deployments must provide
  the same properties (one origin, HTTPS, the headers, a trusted-proxy setting that only trusts
  the proxy).

## 2. Trust boundaries

```
 [browser] ──HTTPS──> [proxy] ──frontend──> [auth] [api] ──data──> [db]
  untrusted   TLS edge   internal network      │      │     internal network
                                               │      └──egress──> [bucket provider]  untrusted storage
                                               │      [worker] ──> [decoder child]    untrusted input
```

| Boundary | What crosses it | Controls |
|---|---|---|
| Internet to proxy | Every request, uploads, credentials | TLS (automatic certificates, HSTS); request-size limits (16 MiB for upload parts, 1 MiB otherwise); header timeouts; security headers (CSP, frame denial, nosniff, Referrer-Policy, Permissions-Policy, COOP, CORP; decrypted media keep their own stricter `default-src 'none'; sandbox` and `no-referrer`) |
| Proxy to auth and api | Requests with the client address in `X-Forwarded-For` | Internal network; Caddy discards client-sent `X-Forwarded-For`; auth and api trust it only from the proxy's fixed address, so a client cannot choose the address used for rate limits and the audit log. No auth-to-api endpoint exists; `/api/internal/*` is reserved and answers 404 at the proxy |
| Browser session | The `__Host-` session cookie | `HttpOnly; Secure; SameSite=Lax`, HMAC-signed with `BETTER_AUTH_SECRET`, validated against the database on every request; CSRF header plus origin checks on every state-changing request (auth/README.md, "Security design") |
| api and worker to the bucket | Encrypted objects only | AES-256-GCM envelope encryption before upload; the provider never receives keys or plaintext; private bucket enforced by the connection check |
| Services to Postgres | Metadata in plaintext, keys only wrapped | Internal network, no published port, password authentication; disk encryption is the operator's duty |
| Worker to decoder child | Decrypted original bytes (hostile input) | Separate process with a deadline, memory and CPU limits, clean environment, no file on disk, an audit hook refusing sockets and new processes; see the gaps below |

## 3. What is encrypted where

| Data | At rest | In transit |
|---|---|---|
| Originals, thumbnails, previews, database backups | Encrypted (OPHE v1, per-object data keys under per-library keys under the master key) in the bucket | Browser to proxy: TLS. Server to bucket: TLS (your endpoint's scheme; the bundled SeaweedFS is plain HTTP on an internal network) |
| Library and system keys | Postgres, wrapped by the master key | Never leave the host |
| Master key | `master.key` on the host (0600, uid 10001) and the offline recovery kit | Shown once at setup or rotation, over TLS, `Cache-Control: no-store` |
| Bucket credentials | Postgres, sealed under a key derived from the master key | Sent once over TLS by the owner |
| Metadata: file names, dates, GPS, place names, tags, people names, embeddings | **Plaintext** in Postgres (needed for search and filters) | Proxy to services on internal networks, unencrypted |
| Decrypted video during transcoding | The worker's scratch tmpfs (RAM; swap must be encrypted or off), one 0700 directory per job, removed when the job ends | n/a |
| Passwords | argon2id hashes in Postgres | TLS |
| Session tokens | Postgres (useless as a cookie without `BETTER_AUTH_SECRET`) | Cookie over TLS |
| `.env` secrets | Host file (keep it 0600) and container environment | n/a |

Between the proxy and the services traffic is plain HTTP inside Docker networks on the same host.
That is acceptable because the host is already trusted with the keys; do not split the stack
across hosts without adding TLS.

## 4. What the operator can see

The operator (anyone with root or Docker access on the host) can read everything: the master key,
every photo (by decrypting with it), all metadata, the audit log and the environment secrets. The
encryption protects the library from the **storage provider** and from anyone who gets the bucket
or its credentials, not from the operator ([encryption.md section 2](./encryption.md)). Members are
told this when they accept an invite (09 R11). An end-to-end encrypted mode is not part of v1.0.

What a thief of each piece learns:

| Stolen | Exposed |
|---|---|
| The bucket, or its credentials | Object sizes, counts and timing; no content |
| A database copy without the key file | All metadata in plaintext; no photo content |
| The key file or the recovery kit, plus the bucket | All photo content |
| A powered-off disk with full-disk encryption | Nothing |
| A running host | Everything |

## 5. Album sharing

An album's owner can share it by email with other people (SHR-5; API in
[server/README.md, "Album sharing"](../../server/README.md#album-sharing)).

**Everyone needs an account.** No album, thumbnail, original or download is readable without a
signed-in session whose user is a recipient of the album. There is no anonymous access and no
link-only access, and no media URL works with a token alone.

* **Invite links create an account and nothing else.** The link (`/invite#<token>`, the auth
  service's normal member invite) can only be used to create an account. The acceptance page
  learns nothing about the album from it: `POST /link/inspect` returns the invite's purpose,
  role, expiry and whose photos the account will see (everyone's, or those of shared albums), and no
  album title, cover or id. Server routes never accept an invite token.
* **Pending shares attach only to the same email.** A pending share becomes active only when
  someone signs up through a link made for a share with that email, using that email.
  The auth service does this in the sign-up transaction. Until then the share grants nothing
  (`user_id` is null).
* **Download links need the session too.** `POST /api/downloads/links` returns a five-minute URL
  for a native browser download. It works only with the session cookie of the user who made it,
  and access is checked again when it is used. A leaked URL is useless on its own.

**Who can see what.**

* **The operator can read everything**, shared or not (section 4). Sharing does not change that,
  and the encryption does not protect a shared album from the operator.
* **Recipients see only what is shared with them.** They can read the shared album's assets that
  are not in the trash, and their RAW+JPEG partners: rows, thumbnails, previews, video,
  originals and ZIP downloads. Through the album they cannot read or list anything else of the owner's library:
  timeline, other albums, favorites, trash or change feed. The rule is one SQL predicate
  (`media/access.py::can_read_filter`), and the listing and download code reuses it. Favorites
  are per user, and the owner's favorite flags are not shown to recipients.
* **Where a photo was taken is not shown to other people** in the album, and is removed from the
  files they download, unless the person whose photo it is included it (OP-063). A file it cannot be
  removed from is refused, not sent with its location. What this does not find is listed in
  server/README.md, "Location in shared albums"; the date's UTC offset stays visible.
* **The shared library** (off by default; `sharing/library.py`, server/README.md "Shared library")
  is the one other way. While the owner has it on, accounts with access to all photos read each other's
  assets that are not in the trash and did not fail, never write them. The rule is one SQL
  subquery on the setting and both accounts, evaluated by every statement, so switching it off or
  taking access away counts from the next request. The default of the column is the narrow one: an
  account made by anything that does not know it sees only albums. What an account gets is
  written with its invite and copied when that is accepted; nothing in that request can change it.
  Only the owner can switch it or change somebody's access, and both are audited. Somebody
  who has only albums is not told that it exists.
* **Contributors** add assets of their own library. Those stay in the contributor's library and
  become readable to the album's owner and other recipients while they are in the album.

**Revoke semantics.**

* Revoking (or a recipient leaving, or deleting the album) deletes the share row.
* Every request after that commit is checked against the database: media requests, listings and
  download links answer 404. The recipient's open event streams stop following the album when
  the revoke's notification arrives, normally within milliseconds.
* The api's ciphertext cache sits below the access check, so a cached thumbnail is not served to
  a revoked recipient.
* A revoked contributor's assets leave the album.
* A revoked pending share's invite is deleted, so its link stops working.
* **A file that was downloaded cannot be un-shared.** Originals, ZIP archives and anything the
  browser cached while the share was active stay with the recipient. Revoke prevents further
  access only. Share with people you would trust with a copy.

**Other notes.**

* **Whether an email has an account** is revealed to a member who shares with it: an unknown
  email answers 403 `invite_required` instead of creating an invite. This is necessary for the
  member to know that an admin must invite the person. Owners and admins, who can see the account
  list anyway, get an invite instead. Share creation is rate-limited per user
  (`OPENPHOTOS_SHARE_RATE_PER_MINUTE`, default 20), so this cannot be used as a fast oracle.
* **Creating an invite through a share** needs a session younger than
  `OPENPHOTOS_ELEVATED_SESSION_HOURS`, as the admin invite route does. A stolen old session
  cannot mint accounts.
* **Members creating invites** is off by default. `OPENPHOTOS_MEMBERS_CAN_INVITE=true` lets any
  member bring new people onto the instance through a share. Turn it on only if every member may
  decide who gets an account.
* **Mail.** The optional notification mail carries the invite link for new people. With SMTP
  configured, the invite token sits in the `share-email` job's payload in Postgres until the job
  ends, also when it fails for good, then it is removed. The mail itself crosses your SMTP provider. As with any invite
  link, whoever holds it can create the account; signing up with the invited email (which is in
  the mail) also attaches the album. Use STARTTLS or port 465, and revoke the share if a link
  went astray (that deletes the invite).
* **Audit.** Shares, role changes, revokes, leaves and share invites are written to the audit
  log, without tokens.

### Forgotten passwords

With SMTP configured, anybody can ask for a reset link on the sign-in page (`POST
/api/auth/forgot-password`, `auth/src/forgot.ts`; the mail: `openphotos/auth/mail.py`).

* **A mailbox is as good as the account.** Whoever reads a person's mail can set a new password, the
  owner's too, and so reach the server's admin pages. Without SMTP that way does not exist. A
  second mail says that the password was changed.
* **The answer never tells whether there is an account.** One SQL statement does the same for every
  address and queues exactly one job, an empty one if there is nothing to send: on Cloudflare
  anybody can see at `/api/health/worker` whether the worker runs. Status, body and headers are equal,
  and the answer goes out at the next whole second after the request, so the few milliseconds of the
  extra row do not show. What is left: sending a mail keeps the worker busy a second or two longer
  than an empty job, and longer while the mail server fails and it tries again. Somebody who watches the
  worker of an otherwise idle server closely could tell. That the server sends no mail at all is said openly.
* **Limits.** 10 requests an hour per client address (429), and 3 mails an hour per account. The
  second one is not visible from outside; the audit log has it (`user.forgot_password`: `mail_queued`,
  `no_account`, `account_disabled`, `too_many`, without the address that was typed in). Many client addresses
  can still keep the worker awake, which costs money on Cloudflare.
* **Asking changes nothing.** Sessions, the password and the owner's links stay. Links asked for
  earlier stay valid too, for their hour: if a new request ended them, anybody could keep a
  person from ever using one. There are at most three, because the limit and the links last equally long, so
  whoever has used up the limit has a link that works.
* **Using a link** sets the password and, in the same transaction, ends all sessions, all connected
  apps and all other reset links. Opening it uses nothing up, so mail scanners do no harm. Passkeys stay, as with
  every password change: the mail about the change asks to look at them.
* **The token** is random (256 bits), stored as a hash, and in the link's fragment, which browsers send to
  no server; the sign-in pages send no referrer to other sites either. The worker needs it for the mail, so it is in the
  job's payload until the job ends, however it ends. The link is built from `OPENPHOTOS_PUBLIC_URL`,
  never from the request.
* **The auth service does not have the SMTP password.** It learns only that mail is on (`OPENPHOTOS_MAIL`,
  derived from the settings). The owner's test mail says what is wrong in fixed words and the
  server's three-digit code; the mail server's own text is neither shown nor logged.

## 6. Known gaps

* **No seccomp filter for the decoder child.** Docker's default seccomp profile blocks `unshare`,
  so in a container the child cannot drop into an empty network namespace; it relies on the Python
  audit hook, which stops Python code but not native code. A memory-corruption bug in libvips,
  libheif or libde265 that reaches code execution could open sockets with the worker's network
  access (Postgres and the internet, for the bucket). Mitigations in place: non-root, read-only
  root filesystem, no capabilities, `no-new-privileges`, memory and PID limits, a clean
  environment without database URL or keys. Next steps: a seccomp filter for the child (allowing
  little more than read, write, mmap and futex), and an egress policy limiting the worker to the
  database and the bucket host (codecs.md section 5).
* **Auth lockout limits.** Sign-in is rate-limited per client address and route (5 a minute), with
  counters in Postgres; there is no per-account lockout. A distributed guesser is limited only per
  address. Passwords must be 12+ characters and not common, and passkeys are available. Rate
  limits depend on the proxy reporting the client address correctly (section 2); a misconfigured
  `trusted_proxies` makes every client share one limit, or lets clients pick their own address.
* **Metadata in plaintext.** Only disk encryption protects Postgres at rest, and the server cannot
  verify that it is on.
* **The worker and the API have general outbound access** (they must reach a bucket anywhere).
  Restrict it with a host firewall if your bucket's addresses are known.
* **The auth service can crash** on a request that arrives while Postgres is unreachable (an
  unhandled rejection in the database driver path); Docker restarts it. Follow-up.
* **Swagger UI** at `/api/docs` is reachable but blocked by the CSP (it loads scripts from a CDN);
  the OpenAPI document at `/api/openapi.json` is public. Neither exposes data.
* **No image signing or published images yet.** Images are built on the host from the repository
  with pinned base digests; SBOMs and vulnerability scans run in CI only.
* **libvips carries loaders OpenPhotos never uses** (PDF, SVG and others from Debian's package).
  They are unreachable from user data (magic-byte allow-list, `VIPS_BLOCK_UNTRUSTED`), but a
  slimmer libvips build would remove the code entirely (codecs.md sections 2 and 9.4: the inventory found ImageMagick's libmagickcore, poppler and librsvg as hard dependencies of the Debian package).

## 7. Map tiles and the CSP

Tiles, style and glyphs are served by the API under `/api/maps/*` (server/README.md, "Maps") and need a
session. The policy stays as it is (`default-src 'self'; img-src 'self' data: blob:; connect-src 'self'`
and so on). What the client map (OP-045) must do to work under it:

* Call MapLibre's `setWorkerUrl()` with the worker file served from `'self'` (a hashed asset). MapLibre 6 has no
  separate CSP build any more: its one ES module build evaluates code only to load plugin scripts, which
  OpenPhotos does not use, and `src/map/MapCanvas.tsx` bundles
  `maplibre-gl-worker.mjs` as a same-origin module worker (`e2e/map.spec.ts` fails on any CSP violation). The
  CSP build of versions up to 5 was needed because the default build starts its worker from a `blob:` URL, which
  `worker-src` (falling back to `script-src`, then `default-src 'self'`) would refuse. If that could not be done,
  the alternative is to add `worker-src 'self' blob:` to the policy in `deploy/Caddyfile`, `vite.config.ts`
  and `index.html` together (`scripts/check-csp.mjs` keeps them equal). That is a loosening and is not
  needed for the assets served here.
* Tile, style and glyph requests are `fetch()` to the same origin: covered by `connect-src 'self'`. The
  style's URLs are absolute on the request's own origin, because MapLibre resolves them in workers.
* Images drawn on the canvas (photo markers) need `img-src blob: data:`, already present.
* The style uses no sprite and no external font, so no `font-src` or `img-src` entry is added.

The map data is public OpenStreetMap data. The extra archives in the bucket are not encrypted (see "Maps" in
the server README); they hold nothing about the library. An anonymous request for any `/api/maps` URL gets
401, headers included.
