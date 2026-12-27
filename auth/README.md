# OpenPhotos auth service

Sign-in, sessions, first-run setup, invites, roles and password resets for OpenPhotos, built on
[Better Auth](https://better-auth.com/) (MIT) and running on Node. It shares the server's
Postgres database: Alembic (`server/migrations`) owns every table, this service included, and
Better Auth never migrates. The FastAPI server validates the session cookie this service sets
(`server/README.md`, "Session cookie contract"). Decision: `docs/product-plan/11-decisions.md`
Q19b. Licensed AGPL-3.0, like the rest of the repository.

```
browser ──> one origin ──┬─ /api/auth/*  ──> auth service (this, Node, port 8081)  ─┐
                         ├─ /api/*       ──> FastAPI (server/, port 8080)          ├─> Postgres
                         └─ /            ──> web client (static)                   ─┘
```

In development the Vite dev server is that origin (`vite.config.ts` proxies `/api/auth` and
`/api`); in production it is the Caddy proxy of `compose.yml` (`deploy/Caddyfile`, guide in
`docs/self-hosting.md`). There, `OPENPHOTOS_FORWARDED_ALLOW_IPS` is the proxy's fixed address, so
only the proxy's `X-Forwarded-For` decides the client address.

## Layout

```
auth/
  src/
    main.ts         process entry point: config, pool, HTTP server, setup token
    server.ts       node:http server: health, client address, guard, Better Auth handler
    auth.ts         Better Auth options (every security-relevant option is explicit)
    plugin.ts       OpenPhotos plugin: setup, invites, reset links, hooks, audit
    forgot.ts       "Forgot password?": the link and its mail, limits, equal answers
    guard.ts        route allowlist and CSRF check in front of Better Auth
    schema.ts       Better Auth model and field names mapped onto the Alembic tables
    accounts.ts     user and link SQL (setup and invite acceptance)
    access.ts       roles and permissions for the admin plugin
    password.ts     argon2id hashing (@node-rs/argon2)
    policy.ts       password policy (ported unchanged from the Python server)
    audit.ts, client-ip.ts, config.ts, db.ts, errors.ts, ids.ts, log.ts, tokens.ts
  test/
    unit/           no database: policy, hashing, config, cookie contract, Better Auth on an
                    in-memory database with the production options
    integration/    Postgres: setup, invites, roles, disabling, reset links, rate limits
    e2e/            the auth service and FastAPI as real processes (CI job "integration")
  scripts/print-schema.ts   prints the tables and columns Better Auth expects
```

## Run

Node 22.18 or later (TypeScript runs directly; CI and the image use Node 24). The database must
be at the Alembic head first (`cd server && uv run alembic upgrade head`).

```sh
cd auth
npm ci
export BETTER_AUTH_SECRET="$(openssl rand -base64 32)"   # the same value for FastAPI
export OPENPHOTOS_DATABASE_URL=postgresql://openphotos:openphotos@localhost:5432/openphotos
export OPENPHOTOS_COOKIE_SECURE=false                     # plain-http development only
npm run dev                                               # http://127.0.0.1:8081/api/auth/health
```

`npm run build && npm start` runs the compiled output (`dist/`), as the Docker image does. The
image (`Dockerfile`) holds only the compiled code and the production dependencies:
`npm ci --omit=dev` alone would keep Vitest, Vite and their trees, because Vitest is an optional
peer of better-auth (npm marks such packages `devOptional`), so `scripts/prune-production.mjs`
then deletes every installed package the runtime dependencies do not reach (following
dependencies, optional dependencies such as the argon2 binaries, and required peers, not optional
peers). npm, npx and corepack are removed from the runtime image too.
`docker compose -f compose.dev.yml up --build` from the repository root runs everything.

### First-run setup

While no user exists the service logs `First-run setup is open. Setup token: ...` at startup
(`docker compose -f compose.dev.yml logs auth`). The setup screen sends that token with the owner's
email, name and password to `POST /api/auth/setup`, which creates the owner and their credential
account in one transaction and signs the owner in. (The server creates the owner's library on
their first request; see "Libraries" below.) The token stops someone who
reaches a fresh instance before its operator from claiming it. Setup takes a Postgres advisory
lock inside that transaction, so concurrent requests (from any number of auth processes) create
exactly one owner; afterwards the route answers 409 `SETUP_COMPLETE` for good. Set
`OPENPHOTOS_SETUP_TOKEN` to pin the token (needed with more than one auth process).

## Configuration

Names shared with the FastAPI server mean the same thing in both, so one environment file can
configure both services.

| Variable | Default | Meaning |
|---|---|---|
| `BETTER_AUTH_SECRET` | required | Signs the session cookie (HMAC-SHA256); FastAPI verifies with the same value. 32+ random characters: `openssl rand -base64 32`. Changing it signs everyone out |
| `OPENPHOTOS_DATABASE_URL` | `postgresql://openphotos:openphotos@localhost:5432/openphotos` | The server's database; the SQLAlchemy form `postgresql+psycopg://...` is accepted too. TLS as in libpq: `sslmode=require` encrypts without checking the certificate, `verify-ca` checks the chain against `sslrootcert`, `verify-full` checks the chain and the host name against Node's trusted roots (plus `NODE_EXTRA_CA_CERTS`) or `sslrootcert=<file>` (`sslrootcert=system` means Node's roots). `prefer` and `allow` are refused (they could fall back to plain text). Managed Postgres (PlanetScale): `sslmode=verify-full`, direct port 5432 |
| `OPENPHOTOS_AUTH_DB_POOL_MAX` | `5` | Most connections the auth service opens (node-postgres pool) |
| `OPENPHOTOS_PUBLIC_URL` | `http://localhost:5173` (required in production, must be https) | The public origin. Base URL for Better Auth, always a trusted origin, prefix of invite and reset links |
| `OPENPHOTOS_TRUSTED_ORIGINS` | none | Extra origins allowed to send cookie-bearing requests, comma-separated |
| `OPENPHOTOS_COOKIE_SECURE` | `true` | `false` drops `Secure` and the `__Host-` prefix, for plain-http development only; refused in production |
| `OPENPHOTOS_ENVIRONMENT` | `development` | `development`, `test` or `production` |
| `OPENPHOTOS_AUTH_HOST`, `OPENPHOTOS_AUTH_PORT` | `127.0.0.1`, `8081` | Listen address (the image uses `0.0.0.0`) |
| `OPENPHOTOS_SESSION_IDLE_DAYS` | `30` | Sliding expiry |
| `OPENPHOTOS_SESSION_MAX_DAYS` | `90` | Absolute session lifetime |
| `OPENPHOTOS_ELEVATED_SESSION_HOURS` | `12` | Maximum session age for owner and admin routes (Better Auth `freshAge`) |
| `OPENPHOTOS_INVITE_TTL_DAYS` | `7` | Invite link lifetime |
| `OPENPHOTOS_RESET_LINK_TTL_HOURS` | `24` | Reset link lifetime |
| `OPENPHOTOS_SETUP_TOKEN` | generated per process | Fixed setup token (16+ characters) |
| `OPENPHOTOS_SETUP_TOKEN_REQUIRED` | `true` | `false` skips the setup token (only on a machine nobody else can reach) |
| `OPENPHOTOS_FORWARDED_ALLOW_IPS` | `127.0.0.1` | Proxies whose `X-Forwarded-For` is trusted for the client address; `*` trusts every peer |
| `OPENPHOTOS_RATE_LIMIT_ENABLED` | `true` | Better Auth's rate limiter |
| `OPENPHOTOS_PASSKEY_RP_ID` | the host of `OPENPHOTOS_PUBLIC_URL` | WebAuthn relying party ID: the domain passkeys are bound to. Changing it later makes every registered passkey unusable |
| `OPENPHOTOS_PASSKEY_ORIGINS` | `OPENPHOTOS_PUBLIC_URL` | Origins a passkey ceremony may come from, comma-separated. Each host must be the RP ID or a subdomain of it, and https in production |
| `OPENPHOTOS_MAIL` | `false` | Whether the server sends mail. `compose.yml` and the Cloudflare Worker set it when `OPENPHOTOS_SMTP_HOST` and `OPENPHOTOS_SMTP_FROM` are set; this service gets none of the SMTP settings |
| `OPENPHOTOS_WORKER_SLEEP` | `false` | Cloudflare only: the worker may be asleep, so an answer that queued a mail asks the edge to wake it (`X-OpenPhotos-Wake-Worker`, which the edge removes) |
| `OPENPHOTOS_AGENTS` | `on` | `off` takes connected apps (Claude) out of the service: no routes, no keys |

## Routes

All under `/api/auth`. Anything not listed answers 404, including Better Auth routes OpenPhotos
does not use (sign-up, email verification and reset, social sign-in, account deletion,
impersonation, admin user creation) and routes a future Better Auth release adds. Errors are
`{"code": "UPPER_SNAKE", "message": "..."}`. Every `POST` needs `X-OpenPhotos-CSRF: 1`, except the token
endpoint, which other servers call: it takes no cookie.

| Route | Who | Purpose |
|---|---|---|
| `GET /setup/status` | anyone | `needsSetup`, `setupTokenRequired`, `mail` (whether the server sends mail) |
| `POST /setup` | anyone, until a user exists | `{setupToken, email, name, password}`: create the owner and sign in |
| `POST /sign-in/email` | anyone | `{email, password}` (Better Auth) |
| `POST /sign-out` | signed in | end the current session |
| `GET /get-session` | anyone | the session and user, or `null`. Reads only; `needsRefresh: true` when the expiry is due to move |
| `POST /get-session` | anyone | the same, and slides the expiry forward when it is due. The web client sends it after it has its answer |
| `GET /list-sessions`, `POST /revoke-session`, `/revoke-sessions`, `/revoke-other-sessions` | signed in | own sessions (listing needs a fresh session) |
| `POST /change-password` | signed in | `{currentPassword, newPassword}`; always ends the other sessions |
| `POST /update-user` | signed in | `{name}` only |
| `POST /link/inspect` | link holder | `{token}`: what an invite or reset link is for (`purpose, role, expiresAt, email, name, invitedBy, sees, locations`) |
| `POST /invite/accept` | link holder | `{token, email, name, password, acknowledgeOperatorAccess: true}`: create the account, sign in |
| `POST /forgot-password` | anyone | `{email}`: mail a reset link to the address if it has an account. Always `{status: true}`; 409 `MAIL_OFF` when the server sends no mail |
| `POST /link/reset-password` | link holder | `{token, newPassword}`: set the password, end all sessions, connected apps and other reset links, sign in |
| `POST /invite/create`, `GET /invite/list`, `POST /invite/revoke` | owner, admin (fresh) | invite links; admins: member invites only |
| `GET /admin/list-users` | owner (fresh) | users (admin plugin) |
| `POST /admin/set-role` | owner (fresh) | `{userId, role}`: exactly one of owner, admin, member |
| `POST /admin/ban-user`, `/admin/unban-user` | owner (fresh) | disable (ends every session at once) or re-enable |
| `POST /admin/create-reset-link` | owner (fresh) | `{userId}`: a single-use reset link to pass on (no mail is sent) |
| `GET /passkey/generate-register-options` | signed in (fresh) | WebAuthn creation options; sets the signed challenge cookie |
| `POST /passkey/verify-registration` | signed in (fresh) | `{response, name?}`: store the passkey (name up to 64 characters) |
| `GET /passkey/generate-authenticate-options` | anyone | WebAuthn request options (signed out: no `allowCredentials`, the browser offers its discoverable passkeys) |
| `POST /passkey/verify-authentication` | challenge holder | `{response}`: sign in with a passkey |
| `GET /passkey/list-user-passkeys` | signed in | own passkeys (no public keys) |
| `POST /passkey/update-passkey` | signed in | `{id, name}`: rename an own passkey |
| `POST /passkey/delete-passkey` | signed in (fresh) | `{id}`: remove an own passkey |
| `GET /oauth2/authorize` | an app, in the person's browser | start of connecting an app. Without a session: to the page `/connect` for the sign-in, and nothing about the app is looked at. With one: the app's description is read, then to the page with the signed question |
| `POST /connect/inspect` | signed in, with the signed question | `{oauth_query}`: who asks, where the answer goes, which permissions (`name, site, known, sendsTo, permissions, stays`) |
| `POST /oauth2/consent` | signed in, with the signed question | `{accept, scope, oauth_query}`: the answer of the person; `url` is where the browser goes with it. A yes needs a session of the last 12 hours (403 `SESSION_NOT_FRESH`) |
| `POST /oauth2/token` | an app a person has seen | form: a code with its PKCE verifier, or a refresh token, for tokens |
| `GET /health` | anyone | `200 {status: ok}` while the database answers (`SELECT 1`, remembered for a second); `503 {status: unhealthy, database: unreachable}` while it does not |

Roles: **owner** (everything; several are allowed), **admin** (manages member invites; cannot
change roles, disable users or issue reset links), **member**. Owners cannot change their own
role or disable themselves, and a database trigger (revision 0009) refuses any change that would
leave no active owner, also when two owners demote each other at the same moment. "Fresh" means
signed in within the last 12 hours; an older session gets 403 `SESSION_NOT_FRESH` and the client
signs in again.

Invite and reset links are returned once, as `token` and `link`
(`{OPENPHOTOS_PUBLIC_URL}/invite#<token>` or `/reset#<token>`, with the token in the fragment so it
never reaches logs or `Referer`). Only `SHA-256(token)` is stored, in the server's `invites` table.
Links are single use (the row is locked while it is used); invites expire after 7 days and reset
links after 24 hours, and a reset link the owner makes voids the user's earlier ones. A link from "Forgot password?"
works for one hour and voids nothing: anybody can ask for one. Using any reset link, or changing the
password, voids all of the user's others. Demoting or disabling a user
voids the unused links they created that they could no longer create.

## Security design

| Topic | Choice |
|---|---|
| Session cookie | `__Host-openphotos.session_token`: `HttpOnly; Secure; SameSite=Lax; Path=/`, no `Domain`, `Max-Age` 30 days. The `__Host-` prefix comes from `advanced.cookiePrefix`; Better Auth's own secure prefix (`__Secure-`) would still let a sibling subdomain set the cookie. `openphotos.session_token` without `Secure` when `OPENPHOTOS_COOKIE_SECURE=false`. No cookie cache: every request reads the session row, so revocation is immediate |
| Cookie value | `token.signature`, URL-encoded. The token is Better Auth's (32 alphanumeric characters from a CSPRNG, about 190 bits) and is stored as is in `sessions.token`; the signature is HMAC-SHA256 with `BETTER_AUTH_SECRET`, so a token read from the database cannot be replayed as a cookie without the secret. The bearer plugin is not enabled |
| Session lifetime | 30-day sliding expiry (refreshed at most once a day through `POST /get-session`), 90-day absolute lifetime (a database hook caps every refresh, and FastAPI checks `created_at`), 12 hours for owner and admin routes and for listing sessions |
| Password hashing | argon2id through `@node-rs/argon2` (MIT; RustCrypto `argon2`; prebuilt for linux x64 and arm64, glibc and musl): m = 19 MiB, t = 2, p = 1, 16-byte salt, 32-byte hash, PHC strings, NFKC normalization first. The same parameters and format as the Python server, so existing hashes verify unchanged (tested with vectors made by `argon2-cffi`) |
| Password policy | 12 to 1024 characters after NFKC, no composition rules; refused if common, a keyboard or alphabet run, a short repeated pattern, a common word with digits, or the user's own name or email. Applied on setup, invite acceptance, reset and password change |
| Enumeration | Better Auth answers an unknown email and a wrong password with the same 401 `INVALID_EMAIL_OR_PASSWORD`, and hashes the submitted password for an unknown email, so the work is similar. `forgot-password` does the same work for every address and answers at a whole second ([security.md](../docs/design/security.md#forgotten-passwords)). A disabled account gets 403 `BANNED_USER` only after the correct password |
| Rate limiting | Better Auth's limiter, counters in Postgres (`rate_limits`): they survive restarts and are shared by every auth process, like the old `auth_throttle`. Per client address and route: sign-in and password change 5 a minute, setup, invite acceptance and link routes 10 a minute, everything else 100 a minute; then 429 with `X-Retry-After`. `forgot-password` has 10 an hour per client address, and 3 mails an hour per account, counted in the same table under a keyed hash of the address and never told to the caller (`src/forgot.ts`). The two routes every start of the app asks for, `get-session` and `setup/status`, have the same 100 a minute but are counted in the process (`src/read-limit.ts`): they give nobody a guess at a secret, and counting in Postgres took three round trips before the route began |
| Client address | Resolved once by the HTTP server from the socket and, only when the peer is in `OPENPHOTOS_FORWARDED_ALLOW_IPS`, `X-Forwarded-For` (rightmost untrusted hop). Written into an internal header Better Auth reads, overwriting anything a client sent |
| CSRF | Every `POST`, `PUT`, `PATCH` and `DELETE` needs `X-OpenPhotos-CSRF: 1` and must not be `Sec-Fetch-Site: cross-site` or `same-site`: the FastAPI rule, checked before Better Auth sees the request. It also covers cookie-less routes (sign-in, setup, invite acceptance) against login CSRF. Better Auth's origin check then requires a trusted `Origin` on every cookie-bearing state-changing request. `SameSite=Lax` is a third layer |
| Allowlist | Only the routes above are reachable (`src/guard.ts`); `disabledPaths` also lists the unused password-reset, sign-up, deletion and email-change routes |
| Audit log | The server's `audit_log`: setup (success and failure), sign-in success and failure, logout-all, invite create, revoke and accept, role change, disable, enable, password change (and wrong current password), reset-link create and use, forgotten passwords (without the address typed in). Details hold ids, roles, reasons and the client address; a guard refuses keys that look like passwords, tokens, hashes, emails or cookies |
| Admin plugin | Roles owner, admin, member with explicit permissions (`src/access.ts`); `adminRoles: ["owner"]`. Impersonation, user creation, deletion and password setting by admins are unreachable |
| Passkeys | `@better-auth/passkey` (SimpleWebAuthn), configured in `src/passkeys.ts`. RP ID and allowed origins come from configuration and are checked at start-up. Resident keys and user verification are required (a passkey alone is a full sign-in, so it must also prove the user: PIN or biometric); attestation is `none`. Challenges live 5 minutes in `verifications`, bound to a signed cookie, and are deleted on use, so a replayed assertion fails; signature counters are checked when the authenticator keeps one. Registering or deleting a passkey needs a fresh session, so a stolen old cookie cannot add a backdoor credential; registration never creates a session; a user can only list, rename or delete their own passkeys. A disabled user cannot sign in with a passkey (the admin plugin refuses the session). Passkey sign-in is limited to 5 attempts a minute per address, option generation to 10. Added, renamed and removed passkeys and passkey sign-ins (success and failure) are audited without key material |
| Connected apps | `@better-auth/mcp`, `cimd` and `jwt` with the rules of `src/connect.ts` (whole picture: [connecting-agents.md](../docs/design/connecting-agents.md)). Only public clients with PKCE S256, only authorization code and refresh token, only for `/mcp`; no registration. The person is asked every time, and nothing sends the browser to the app before they have answered: a request that cannot work ends on `/connect`. Access tokens are Ed25519-signed JWTs of 15 minutes that only `/mcp` accepts; refresh tokens rotate, are stored hashed and end after 60 days without use. An app's description is fetched only for somebody who is signed in, from a public address over https, without redirects, at most 5 KB in 5 seconds. A new password, a reset link and disabling the account end every connection and every code that was given out |
| Telemetry | Off (`telemetry.enabled: false`) |

## Database

**While Postgres is down or restarting** the service stays up. The pool and every checked-out
connection have error handlers (an `error` event with no listener would end the process), a
request that fails because the database cannot be reached answers `503` with
`{code: "DATABASE_UNAVAILABLE", message}` and `Retry-After: 5` (Better Auth's own 500 is checked
against `SELECT 1` first, so only real outages become 503), `/health` reports 503, and a stray
connection error that reaches the top is logged instead of exiting. At startup the service listens
at once and waits for the database with backoff (0.5 s doubling to 15 s) before it checks the
schema, instead of exiting while Postgres is still coming up.


`src/schema.ts` maps Better Auth's models and fields onto the tables Alembic creates:
`user` → `users` (`name` → `display_name`), `session` → `sessions`, `account` → `accounts`,
`verification` → `verifications`, `rateLimit` → `rate_limits`, `passkey` → `passkeys`, `jwks` →
`jwks`, and the tables of connected apps → `oauth_*`, all with snake_case columns. Ids are UUIDv7, like the server's. At startup the service asks Better Auth to
compare the tables and columns it needs with the database (read-only) and exits with code 3 if
they differ; Better Auth also refuses queries against a mismatched schema. Nothing here creates or
changes tables. When you upgrade Better Auth or add a plugin, run
`node scripts/print-schema.ts` and compare its output with the models in
`server/src/openphotos/db/models.py`; a difference needs an Alembic revision.

Setup and invite acceptance write `users` and `accounts` (provider `credential`) directly, in one
transaction with the audit entry, matching the rows Better Auth writes itself.

### Pending album shares

When an album is shared with an email that has no account, the server writes a member invite
(same token format and hash as `/invite/create`) and a pending `album_shares` row that points at
it (server/README.md, "Album sharing"). Invite acceptance then calls `attachPendingShares`
(`src/accounts.ts`) in its transaction. Only when the invite used was made for a pending share
whose email equals the new account's (lowercased and trimmed) does it set `user_id` and
`accepted_at` on every pending share for that email. It also deletes the other
unused invites made for those shares and records `album_shares_attached` in the `invite.accept`
audit entry. Acceptance shows nothing of the album: `/link/inspect` answers only the invite's
purpose, role and expiry, plus `invitedBy` (the display name of whoever made the invite, `null`
for a reset link) and `sees`: `everyone` for an invite to a server with a shared library
(`locations`: with where photos were taken), `shared` for one that came with an album, else `own`.

### Library access

`invites.library_access` and `users.library_access` (migration 0034) say what an account sees when the
server has a shared library (server/README.md, "Shared library"). `/invite/create` writes `all`; the
server's invites for album shares are `albums`, which is also the database default.
`/invite/accept` copies the invite's value to the new user in its transaction, and setup writes
`all` for the owner. No request names the value.

### Libraries

This service never creates libraries. Once key setup is complete, a library must get its library
key in the same transaction (OP-019), and library keys are wrapped under the master key, which
only the server holds. So the server creates each user's library on their first request that
needs one (`GET /api/me` today), together with its key (`server/src/openphotos/auth/library.py`):
it takes the key-lifecycle advisory lock and reads "keys set up" from the database, and writes
nothing (503) when keys are set up but the master key is unusable. Kit confirmation gives every
library created before setup its key. A user between sign-up and their first API request has no
library, which nothing can observe: every library-scoped route goes through the server.
An internal "create library" endpoint called by this service was the alternative; it would add a
second shared secret and a cross-service compensation path for no stronger guarantee.

## Checks and tests

```sh
npm run typecheck
npm run lint
npm test
```

The integration tests need a migrated, throwaway Postgres database and are skipped without one:

```sh
(cd server && OPENPHOTOS_DATABASE_URL=postgresql+psycopg://openphotos:openphotos@localhost:5432/openphotos_test uv run alembic upgrade head)
(cd auth && OPENPHOTOS_TEST_DATABASE_URL=postgresql://openphotos:openphotos@localhost:5432/openphotos_test npm test)
```

They truncate the account tables. `OPENPHOTOS_REQUIRE_DB=1` makes a missing database a failure
(CI sets it). `.github/workflows/auth.yml` also runs both services as processes on one database
and checks sign-in through this service followed by authenticated FastAPI calls.

## Round trips

The photos wait for `GET /get-session`, and the database may be 230 ms away
(`test/integration/start.test.ts` counts):

| Request | Round trips |
|---|---|
| `GET /get-session`, signed in | 1: the session and its user (`advanced.database.joins`) |
| `GET /get-session` without a session cookie | 0 |
| `GET /setup/status` | 1 until there is an owner; then 0, because that never changes back while the process runs |

There is still no session cache, in a cookie or in memory: a session that was revoked, a user who was
disabled and an expiry are seen by the next request, here and in FastAPI. After a database is replaced
by an empty one, restart the auth service: it remembers that there was an owner.

## Limits and follow-ups

- Passkeys are an addition to the password, which stays as the fallback; there is no passwordless account yet. Removing the last passkey is allowed.
- The RP ID is fixed at registration: moving the instance to another domain means registering passkeys again.
- Rate limiting is per client address and route. There is no per-account lockout as in the Python
  server, so a distributed guesser is limited only per address.
- Hashes are not re-hashed when the parameters change (they have not changed); add it with the
  first parameter change.
- A new sign-in does not revoke a session the browser already had; that session ends at sign-out,
  revocation or expiry.
- Concurrent last-owner changes are stopped by the database trigger, but the losing request gets a
  500 rather than a specific error code.
- Only one `BETTER_AUTH_SECRET` is supported, because FastAPI verifies the cookie itself.
- This service sends no mail itself: it queues a job for the server's worker ("Forgot password?" and the note
  after a reset). Owners and admins pass the links they make on.
