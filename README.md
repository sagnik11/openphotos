# OpenPhotos

Your photos, in your hands. OpenPhotos is a privacy-first, open-source photo library for people who want to add, browse, search and share their photos without handing the library to an ad platform.

> **Built at Autter**, the code security and vulnerability management platform.

- **[Features](./docs/FEATURES.md)**: everything OpenPhotos does today and what is planned.
- **[User guide](./docs/USER_GUIDE.md)**: uploading, albums, sharing by email, downloads and trash.
- **[Self-hosting](./docs/self-hosting.md)**: running your own server.

## Why OpenPhotos

At Autter, a code security and vulnerability management platform, we kept running out of storage space for our content, much of it very large DSLR photos and RAW files. We needed originals in storage we choose and can grow, a library that stays light to browse, and one album the whole team can upload into with their own accounts, with every file encrypted and nothing public. OpenPhotos is what we built. The full story is in [docs/FEATURES.md](./docs/FEATURES.md#why-we-built-it).

## What works today

Without a server this is a browser-only photo library; with one, the same screens show the server's library (see [Library on a server](#library-on-a-server)). Everything below is covered by automated tests.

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

The production stack (Caddy with automatic HTTPS, the auth service, the API, the worker and Postgres, with your own bucket or a bundled SeaweedFS) is [`compose.yml`](./compose.yml). Follow [docs/self-hosting.md](./docs/self-hosting.md): requirements, HTTPS, first-run setup, the master key and recovery kit, backups, upgrades and your duties as the operator. To run everything on Cloudflare instead (Workers, Containers, PlanetScale Postgres and R2, deployed from GitHub Actions, no server of your own), follow [docs/deploy-cloudflare.md](./docs/deploy-cloudflare.md); note that Cloudflare then runs the code that decrypts your photos. Using Cloudflare only for DNS, R2 or a Tunnel in front of your own server is in [docs/self-hosting.md, section 16](./docs/self-hosting.md#16-behind-cloudflare-vps). The security model and known gaps are in [docs/design/security.md](./docs/design/security.md).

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

When the page is served next to an OpenPhotos server, the top bar shows an **Upload** menu (files, or a whole folder where the browser allows it) and files can also be dropped anywhere on the window. Without a server the button is the old **Add photos**, which keeps photos in this browser only. At startup the app asks `GET /api/health`; a JSON `{"status": "ok"}` means a server is there, and a 404 or a web page means there is none. Anything else (a 5xx, no answer) is a server that is not up: the app waits for it and never opens the browser-only library. A browser that has used a server here before (`src/auth/serverSeen.ts`) treats a 404 or a web page the same way: it says the server cannot be found and opens the browser-only library only when asked to. `npm run dev` and `npm run preview` answer 404 when nothing listens on port 8080. Set `VITE_OPENPHOTOS_UPLOADS=on` or `off` at build time to force the answer.

- **Queue.** How many files upload at once follows the connection, see **Speed**. At most half of them are larger than 64 MiB (`largeBytes`), and one or two places are kept for photos, so photos never wait behind long videos. A file the server is still checking gives its place to the next. Photos (including HEIC, AVIF and RAW) and videos are accepted; every other file is named with the reason. The small files a camera writes next to a video (XML, THM, LRF, SRT and so on) are listed apart. A file the browser reports with 0 bytes is looked at again for a moment before it is refused.
- **Speed.** The app starts with four uploads at once and measures the bytes a second of all of them together, over six seconds at a time (`src/upload/adaptive.ts`). It tries more, up to eight, and stays there only if the total really grew. It goes down when fewer are just as fast, when answers begin to take much longer, and at once when the server answers 429 or 503 or the connection breaks. A try that changed nothing makes it wait longer before the next, so it settles, and it keeps what it learned for the files after that. The number counts files and 8 MiB parts alike: one large video sends up to four parts at a time. At most 64 MiB are on their way at once (32 MiB on phones), and at most as much is read into memory for hashing. With the browser's Save-Data setting it stays at two or fewer; over HTTP/1.1 at four, because a browser opens only six connections and the rest of the app needs some.
- **Small files.** A file of up to 8 MiB, which is most photos, goes to the server as a whole in one request. Larger ones use an upload session: create, send the parts, complete. Every request makes several trips to the database, which can be far away, so this is what decides how fast a folder of photos goes. A server or proxy that does not take whole files gets a session instead.
- **Duplicates.** Files up to 64 MiB are hashed (SHA-256, Web Crypto) and checked with the server first, so one already in your library is never sent. The next 24 files are hashed and checked while others are being sent, so known ones drop out before their turn and new ones start at once. Larger files are sent at once: hashing gigabytes first would take many minutes in which nothing seems to happen. One of them at a time is hashed in 4 MiB chunks in a Web Worker while it is being sent, and if the library turns out to have it, sending stops there. The server compares the hash of every file at the end in any case.
- **Failures.** Dropped connections, 5xx and 429 are retried with exponential backoff and jitter (`Retry-After` is honoured), for up to 12 hours while nothing gets through. A file that keeps failing while others get through is given up after a few tries, so it does not hold a place. If your session ends, uploads wait: sign in again in the same tab and they go on where they were. A session the server has lost or cancelled is replaced by a new one. Going offline pauses uploads and they continue when the connection returns. A file the server refuses (too large, wrong type) shows the reason.
- **Controls.** Pause, resume, cancel and retry per file, or for all; progress, speed and time left per file and overall.
- **Resume after a reload.** The queue (session id, name, size, modified time, a fingerprint of the file's first and last 64 KiB) is kept in IndexedDB. A browser cannot keep a `File`, so after a reload the panel says how many uploads were interrupted; select the same files again and only the parts the server is missing are sent. A file that looks the same but has different content starts over. Files that had not started yet are remembered too, for a week.
- **Keep the tab open.** The page asks the browser to warn before closing and holds a screen wake lock while uploading. On iPhone and iPad, uploads still stop when the screen locks or the app is left.

The client talks to the server only through `src/upload/api.ts`; the contract is in `server/README.md` ("Uploads").

## Library on a server

Signed in to a server whose keys are set up, the grid, favorites, albums, search and the viewer show the server's library (`ServerLibraryStore` in `src/store/server.ts`). Signed out, or with no server, the app uses the browser-only library exactly as before. Both sit behind one interface, `LibraryStore` (`src/store/types.ts`), chosen once at startup.

- **Pages.** The timeline, favorites, an album or a search loads 100 rows at a time with keyset cursors; the next page is asked for when the end of the grid is about two screens away. Server tiles are squares in rows, so a new page adds rows at the end instead of re-flowing the columns above, and only the rows within about a screen and a half of the viewport are in the page (padding stands in for the rest), so a library of tens of thousands scrolls like one of a hundred. Row data stays in memory for the session.
- **Grid loading.** Each row carries the ThumbHash, dominant colour and thumbnail version, so every tile shows its placeholder from the list response with no extra request. A thumbnail is requested only once its tile is within about a screen of the viewport (an IntersectionObserver), through a small queue: top to bottom, left to right, at most six at once, `fetchpriority="high"` for the first screen. A tile that leaves before its image arrives clears its `src`, which cancels the request. While you scroll or wheel faster than about two screens a second nothing new starts; loading resumes 120 ms after you slow down, so the tiles you flew past are never fetched. Tiles use `srcset` with the small thumbnail (`thumb_s`) on ordinary screens and the medium one (`thumb_m`) on high-density screens, or the older `thumb` for photos the server has not regenerated yet. URLs are versioned (`/api/assets/{id}/thumb_s?v=…`) and served as immutable, so each thumbnail is downloaded once. The image fades in over its placeholder (no fade with reduced motion).
- **Viewer.** The server's preview image, falling back to the original when the browser can show it; **Download original** saves the file as uploaded. Videos play the proxy (or the original when it plays as it is) with the poster frame, or say they are still being prepared. A RAW+JPEG pair is one tile, the JPEG, with a **RAW** badge, and the viewer offers **Download JPEG** and **Download RAW**.
- **Processing.** A photo the server has not processed yet shows a "Processing…" tile; one that failed offers **Retry** and **Download**.
- **Edits.** Favorites show at once and are sent with the row's revision (`If-Match`); if the photo changed elsewhere, the latest version is shown and a message says so.
- **Selection.** Click a tile's checkbox, long-press it on a touch screen, or Shift-click to select a range; once something is selected, a click or tap selects instead of opening. The grid is one tab stop: arrow keys move between tiles, Home and End go to the ends of the row (with Ctrl or ⌘, of the list), PageUp and PageDown move a screen, Enter opens, Space selects and Shift with an arrow extends the selection. Ctrl+A (⌘A) selects every photo loaded so far and Escape clears. The selection is kept by photo id (`src/selection/`), so it survives the row windowing; a RAW+JPEG pair is one item. The selection bar is a toolbar (arrow keys between its buttons) under a live count: **Favorite** or **Unfavorite**, **Add to album** (a list of albums plus **New album…**), **Remove from album** and **Use as album cover** inside an album, **Download**, and **Move to Trash**, which asks first and confirms with a toast. The viewer offers **Add to album**, **Use as album cover** and **Move to Trash** through the same code (`src/actions/usePhotoActions.tsx`).
- **Albums.** The Albums page lists each album with its cover, title and count, and **New album** creates one and opens it. An album page is the same windowed grid filtered by the album, with **Add photos** (`/albums/:id/add`, the library grid in selection mode), **Download album**, **Rename album** and **Delete album** (its photos stay in the library).
- **Sharing albums.** Everyone needs an account to see anything, and there are no public links ([decision Q20](./docs/product-plan/11-decisions.md)). On an album they own, **Share** opens a dialog (`src/components/ShareDialog.tsx`): an email and what the person can do: **Can view** (the default: see and download) or **Can add photos** (also upload into the album and add their own photos, for colleagues or anyone who was there too), two cards side by side. Someone with an account sees the album at once; for a new email the server makes a sign-up link, which the dialog shows to copy, with its expiry and whether a mail was sent. The server shows a link only once, so **Copy link again** on a pending invite shares again, which makes a new link and retires the old one. The list of people has each one's role, a pending badge and **Remove**, which asks first ("They lose access immediately. Files they already downloaded stay with them."). The album header shows their initials, then "+N". Creating an invite needs a sign-in less than 12 hours old: on `reauth_required` the dialog offers to sign in again, keeps the share in this tab's sessionStorage, and sends it when the user is back on the album. Every error code has its own message (`error.code.*`).
- **Upload to this album.** On an album page, the owner and contributors of a shared album (not viewers) get **Upload to this album**: the usual file picker, and files dropped anywhere on the page, go through the same upload queue and panel, and each file is added to the album as it finishes (a file the server already has in the user's library adds that photo). The album id is kept with the queue record, so an upload resumed after a reload still goes into the album. The adds are queued beside the upload engine, not in the page (`src/upload/albumAdds.ts`), so they finish when the user leaves the album, and are sent in chunks of up to 200 with `POST /api/albums/{id}/assets` a moment after the last file, not one request per file; the queue is kept in localStorage until it is sent. The album shows its own progress line with the upload panel's bar. If the album is gone or the user can no longer add to it, a toast says so and the photos stay in the library.
- **Shared with me.** `/shared` (sidebar and tab bar) lists the albums other people shared with you: cover, title, owner, count, and **Can view** or **Can add photos**, with a hint on the first visit. An album opens at `/shared/:id` in the same windowed grid: viewers can look and download (the viewer offers **Download original**, not favorite, trash or add to album); contributors also get **Add photos** from their own library (`/shared/:id/add`; the photos stay theirs) and can take out what they added. **Leave album** asks first. The share mail links to `/albums/:id`, which forwards to `/shared/:id`. The list follows the live stream's `album` and `shared-reset` events, so an album appears when it is shared, disappears when the share ends, and its counts follow. An invite accepted for a share lands on Shared with me; the invite page itself shows nothing about the album.
- **Downloads.** `src/download/` decides what a photo, a selection or an album downloads: the original, or both files of a RAW+JPEG pair. One file uses its direct link (`/api/assets/{id}/original?download=1`). Several, a selection or **Download album**, are one ZIP: the client asks `POST /api/downloads/links` for a five-minute link (`{assetIds}` or `{albumId}`; the server adds the RAW of each pair and streams the archive) and clicks it, so the browser's own download manager saves it and nothing is held in memory. The link works only with the session of the user who made it; recipients of a shared album download the same way. Against a server without that endpoint, files are downloaded one at a time, half a second apart (up to 100).
- **Trash and Undo.** Move to Trash calls `POST /api/assets/trash`; the toast's **Undo** (eight seconds) calls `POST /api/assets/restore` and the photos come back through the change feed. Both act on the two files of a RAW+JPEG pair. The Trash page itself is a later task.
- **Live updates.** The app keeps an `EventSource` on `/api/events`. An event only says that something changed; the app then asks `/api/changes` for everything after its sync token, so nothing is missed across reconnects. If the stream cannot be opened, it polls every 15 seconds instead. It also catches up when an upload finishes, when the tab becomes visible again and when the network comes back.

### Moving a browser-only library to the server

If this browser still holds photos from the browser-only version, the library page offers once to upload them. They go through the upload queue (hashed, resumable, and never sent twice: a photo already on the server counts as done), keeping their names and dates; favorites are set and each album becomes a server album of the same name (an existing album with that name is reused). Nothing is removed from the browser until every photo is on the server and you choose **Remove from this browser**. **Not now** hides the offer; **Account → Photos on this device** brings it back. Running it again is safe.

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
| Still finding out | The start screen, with the step that is running; never the browser-only library |
| Server starting (an empty 502 or 503 from the proxy in front of it) | The start screen says so and keeps trying for about four minutes, honouring `Retry-After` |
| Server unreachable | "Cannot reach your server", with the step that failed and Try again |
| A request answers 401 | The session ended: back to sign-in, then back to the same page |

**First-run wizard** (`/setup/*`, owner only; the step is in the URL and focus moves to the heading on each step): setup token (printed in the auth service log), owner account, recovery kit, connect the bucket, done. The kit is created by `POST /api/admin/keys/setup`, shown once (download as text or print; it lives only in page memory, never in storage), and confirmed by typing two groups the server picks. If the page is reloaded before confirming, the kit cannot be shown again; the confirm step says where the key file is on the server. The bucket step (S3, S3-compatible or GCS) runs `POST /api/admin/storage/test` and lists every check with its status (ok, info, warning, failed, unknown, skipped; always as text as well as colour) and what to do about it; **Save** is enabled only for an unchanged form whose last test had no failure. The step can be skipped; the wizard says that nobody can add photos until a bucket is connected, and so do the library, the upload list (files wait in it, and go on by themselves once there is a bucket) and `/admin/storage`, which has the same form.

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
