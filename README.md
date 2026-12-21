# OpenPhotos

Your photos, in your hands. OpenPhotos is a privacy-first, open-source photo library for people who want to add, browse, search and share their photos without handing the library to an ad platform.

## What works today

This is an early, browser-only version. Everything below is covered by automated tests.

- Add several image files at once. Files that are not images are skipped, and the message says how many.
- Browse your photos in a responsive grid.
- Search by photo name or album with `/` or Ctrl+K (⌘K on a Mac).
- Favorite, select and remove photos.
- Open a photo full-screen with the keyboard, and step through the photos with the arrow keys.
- See the albums your photos were filed under, and open one to see its photos. Every added photo goes into an "Imports" album; you cannot create albums yet.
- Share a photo as an image file where your browser supports it, or download it.
- Keep your library between visits.

> [!NOTE]
> Photos are stored in this browser's localStorage, which has a small size limit (usually about 5 MB). When it is full, the app tells you what could not be saved. Photos never leave your device, and clearing site data deletes them.

## Roadmap

OpenPhotos is moving to a self-hosted server that keeps your originals in a storage bucket you own (S3, GCS or another S3-compatible store). Files are encrypted at rest with keys held on your server. The encryption design (`docs/design/encryption.md`, in review) has not yet been independently reviewed.

The full plan is in [docs/product-plan/README.md](./docs/product-plan/README.md). See [CONTRIBUTING.md](./CONTRIBUTING.md) for ways to help.

## Self-hosting

The production stack (Caddy with automatic HTTPS, the auth service, the API, the worker and Postgres, with your own bucket or a bundled SeaweedFS) is [`compose.yml`](./compose.yml). Follow [docs/self-hosting.md](./docs/self-hosting.md): requirements, HTTPS, first-run setup, the master key and recovery kit, backups, upgrades and your duties as the operator. The security model and known gaps are in [docs/design/security.md](./docs/design/security.md).

## Run locally

```bash
npm install
npm run dev
```

Open the local URL printed by Vite. To verify a build:

```bash
npm run lint
npm run typecheck
npm run build
npm test
```

## Uploading

When the page is served next to an OpenPhotos server, the top bar shows an **Upload** menu (files, or a whole folder where the browser allows it) and files can also be dropped anywhere on the window. Without a server the button is the old **Add photos**, which keeps photos in this browser only. At startup the app asks `GET /api/health`; a JSON `{"status": "ok"}` means a server is there. Set `VITE_OPENPHOTOS_UPLOADS=on` or `off` at build time to force the answer.

- **Queue.** Three files upload at once, each sending two 8 MiB parts at a time (`UploadEngine` options `maxFiles`, `partsPerFile`, `maxParts`). Photos (including HEIC, AVIF and RAW) and videos are accepted; other files are skipped and listed.
- **Duplicates.** Each file is hashed (SHA-256, in a Web Worker) and checked with the server first, so a file already in your library is never sent. Files up to 64 MiB are hashed with Web Crypto, larger ones in 4 MiB chunks up to 4 GiB; above that no hash is sent and the server hashes alone.
- **Failures.** Dropped connections, 5xx and 429 are retried with exponential backoff and jitter (`Retry-After` is honoured). A session the server has lost or cancelled is replaced by a new one. Going offline pauses uploads and they continue when the connection returns. A file the server refuses (too large, wrong type) shows the reason.
- **Controls.** Pause, resume, cancel and retry per file, or for all; progress, speed and time left per file and overall.
- **Resume after a reload.** The queue (session id, name, size, modified time, a fingerprint of the file's first and last 64 KiB) is kept in IndexedDB. A browser cannot keep a `File`, so after a reload the panel says how many uploads were interrupted; select the same files again and only the parts the server is missing are sent. A file that looks the same but has different content starts over. Files that had not started uploading before the reload are not remembered.
- **Keep the tab open.** The page asks the browser to warn before closing and holds a screen wake lock while uploading. On iPhone and iPad, uploads still stop when the screen locks or the app is left.

The client talks to the server only through `src/upload/api.ts`; the contract is in `server/README.md` ("Uploads").

## Signing in and first-run setup

Everything here applies only when the page is served next to an OpenPhotos server (the same `GET /api/health` check as uploading). Without one the app is the browser-only library it always was: there is no sign-in, `/sign-in` and the other account addresses redirect to the library, and nothing is downloaded for them.

On load the client asks, in order: is there a server (`/api/health`), is it in setup mode (`GET /api/auth/setup/status`), is someone signed in (`GET /api/auth/get-session`), who (`GET /api/me`), and are the keys ready (owner: `GET /api/admin/keys`; others: `GET /api/uploads`, which answers 409 `setup_incomplete` until the owner confirms the recovery kit). The route guard (`src/auth/guard.ts`) turns the answer into a redirect:

| State | Where you go |
|---|---|
| No server | The library, as before |
| Fresh server (no users) | `/setup` |
| Signed out | `/sign-in?next=<the page you asked for>`; after signing in you return there (only in-app paths are accepted as `next`) |
| Owner, keys not set up or kit unconfirmed | `/setup/kit` until the kit is confirmed |
| Member, keys not ready | "The owner is finishing setup" |
| Server unreachable | "Cannot reach your server" with Try again |
| A request answers 401 | The session ended: back to sign-in, then back to the same page |

**First-run wizard** (`/setup/*`, owner only; the step is in the URL and focus moves to the heading on each step): setup token (printed in the auth service log), owner account, recovery kit, connect the bucket, done. The kit is created by `POST /api/admin/keys/setup`, shown once (download as text or print; it lives only in page memory, never in storage), and confirmed by typing two groups the server picks. If the page is reloaded before confirming, the kit cannot be shown again; the confirm step says where the key file is on the server. The bucket step (S3, S3-compatible or GCS) runs `POST /api/admin/storage/test` and lists every check with its status (ok, info, warning, failed, unknown, skipped; always as text as well as colour) and what to do about it; **Save** is enabled only for an unchanged form whose last test had no failure.

**Other screens.** `/invite/:token` (and `/invite#token`, the form the server issues) and `/reset/:token` for links an owner or admin hands out; `/account` (name, password, signed-in devices with sign-out, passkeys, sign out); `/admin/users` (invite with a role, copy the link, open invites, change roles, disable or enable, reset-password links; owners cannot change or disable themselves); `/admin/storage` (connected bucket, last checks, Recheck). Owner and admin routes need a session younger than 12 hours; when the server says so (`SESSION_NOT_FRESH`, `reauth_required`) the screen offers **Sign in again** and returns to the same page.

**Passkeys.** Add, rename and remove them under `/account`; **Sign in with a passkey** is on the sign-in page, and where the browser supports conditional UI the email field offers saved passkeys (`autocomplete="username webauthn"`). Registration and removal need a fresh session. The relying party ID and origins are server settings (`OPENPHOTOS_PASSKEY_RP_ID`, `OPENPHOTOS_PASSKEY_ORIGINS`, `auth/README.md`).

**Requests.** `src/api/http.ts` is the one place the client talks to the server: same-origin, cookies included, `X-OpenPhotos-CSRF: 1` on every POST, PUT, PATCH and DELETE (the upload client and the Better Auth client both use it), and errors from either service normalised to an `ApiError` with a lower-case `code`, translated through `error.code.*` in the message catalogue. Sign-in answers a wrong password and an unknown email with the same text, and shows the retry time of a rate limit. The auth screens, and the Better Auth client they use, are loaded on demand.

## Principles

1. **Private by default.** A feature should not require a cloud account when a local solution works.
2. **Portable.** Users must be able to export originals and metadata in open formats.
3. **Self-hostable.** Hosted convenience and personal infrastructure should share the same code.
4. **Understandable.** No dark patterns, engagement traps, or opaque organization.
5. **Accessible.** Core flows should work with keyboards, assistive technology, and small screens.

## Stack

React 19, TypeScript, and Vite. The current client has no runtime dependencies beyond React and a self-hosted font.

## License

[AGPL-3.0](./LICENSE). Network-deployed modifications remain open, which helps keep hosted derivatives available to the community. Copyright notice: [NOTICE](./NOTICE). Third-party licenses: [THIRD_PARTY_NOTICES.md](./THIRD_PARTY_NOTICES.md).
