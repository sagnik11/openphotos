# OpenPhotos

Your photos, in your hands. OpenPhotos is a privacy-first, open-source photo library for individuals who want to upload, organize, search, and share memories without handing their library to an ad platform.

## What works today

- Import multiple image files
- Browse a responsive masonry-style library
- Search by photo name or album
- Favorite, select, and remove photos
- Browse album groupings
- View photos full-screen and share with the native Share API
- Persist your library locally in the browser
- Respect keyboard navigation and reduced-motion preferences

> [!NOTE]
> This first MVP is intentionally local-first. Imported photos are stored as browser data and never uploaded to a server. Browser storage has practical size limits; durable self-hosted object storage and sync are on the roadmap.

## Run locally

```bash
npm install
npm run dev
```

Open the local URL printed by Vite. To verify a production build:

```bash
npm run lint
npm run build
```

## Roadmap

- IndexedDB-backed originals and thumbnails
- Optional self-hosted API and S3-compatible storage
- Automatic timeline grouping and EXIF metadata
- User-created albums, drag-and-drop organization, and bulk editing
- Shareable links with expiry and access controls
- Duplicate detection, import/export, and end-to-end encrypted sync
- PWA installation and offline thumbnail browsing

See [CONTRIBUTING.md](./CONTRIBUTING.md) for ways to help.

## Principles

1. **Private by default.** A feature should not require a cloud account when a local solution works.
2. **Portable.** Users must be able to export originals and metadata in open formats.
3. **Self-hostable.** Hosted convenience and personal infrastructure should share the same code.
4. **Understandable.** No dark patterns, engagement traps, or opaque organization.
5. **Accessible.** Core flows should work with keyboards, assistive technology, and small screens.

## Stack

React 19, TypeScript, and Vite. The current client has no runtime dependencies beyond React.

## License

[AGPL-3.0](./LICENSE). Network-deployed modifications remain open, which helps keep hosted derivatives available to the community. Copyright notice: [NOTICE](./NOTICE). Third-party licenses: [THIRD_PARTY_NOTICES.md](./THIRD_PARTY_NOTICES.md).
