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
