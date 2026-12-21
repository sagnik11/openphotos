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
