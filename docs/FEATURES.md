# OpenPhotos features

> **Built at Autter**, the code security and vulnerability management platform.

OpenPhotos is a self-hosted, open-source photo library for people and small teams who want to keep their photos, including very large DSLR and RAW files, in storage they own, and share albums with the people they choose. It is licensed under AGPL-3.0.

- New to OpenPhotos? Start with the [user guide](./USER_GUIDE.md).
- Setting up a server? Read [self-hosting](./self-hosting.md), or [deploy-cloudflare](./deploy-cloudflare.md) to run it on Cloudflare.

Status labels used below:

- **Available**: on `main` and covered by automated tests.
- **Planned**: in the [backlog](./product-plan/10-backlog.md), not built yet.

## Why we built it

OpenPhotos started with a problem of our own. At Autter we create a lot of content, and we kept running out of storage space for it. Much of it is shot on DSLR cameras, so single photos are very large and RAW files are larger still, and the space we had filled up quickly.

We wrote down what we actually needed:

- **Storage we choose and can grow.** Originals live in a bucket we pay for directly (S3, Google Cloud Storage or any S3-compatible store), so adding space means growing the bucket, not moving the library.
- **Heavy files treated as normal.** Big DSLR photos, RAW files and videos upload reliably, resume after a dropped connection, and come back byte for byte when downloaded.
- **A light library to browse.** The grid loads small thumbnails a few at a time as you scroll, so looking through thousands of large photos stays quick and doesn't pull full-size files.
- **One album the whole team can add to.** Each person signs in with their own email, uploads straight into a shared album, and everyone sees the photos arrive.
- **Nothing public by default.** As a security company we wanted every file encrypted before it reaches the bucket, and every view behind a signed-in account. There are no public links.

OpenPhotos is the result: a photo library we run ourselves, built around those needs.

## Built at Autter

Autter is a code security and vulnerability management platform. Security shaped how OpenPhotos is built:
- encryption at rest for every file;
- accounts required to see anything;
- a written threat model in [docs/design/security.md](./design/security.md);
- the open questions stated plainly rather than hidden.

We built OpenPhotos for our own team and released it under AGPL-3.0 so others with the same problem can run it too.

---

## 1. Your server, your bucket

| Feature | Status |
|---|---|
| Self-hosted with Docker Compose: Caddy with automatic HTTPS, web app, auth service, API, background worker, Postgres | Available |
| Runs on Cloudflare with no server of your own: an edge Worker, Containers for auth, API and worker, PlanetScale Postgres, deployed from GitHub Actions ([guide](./deploy-cloudflare.md)). Cloudflare then runs the code that decrypts photos | Planned (the Worker and the deploy workflow are built; it needs the external key mode and a first real deploy) |
| Originals and all derived files stored in **your own bucket**: Amazon S3, Google Cloud Storage, or any S3-compatible store (SeaweedFS, MinIO, Cloudflare R2, Backblaze B2 and others) | Available |
| Bucket connection wizard that tests credentials, permissions and common misconfigurations before saving | Available |
| Bucket credentials encrypted at rest on the server | Available |
| Works on amd64 and arm64 servers | Available |
| Bring back photos the database has forgotten, for example after the database host restored an older copy: one button for the owner, each photo returns to the person who uploaded it | Available |
| Bucket recovery tool: every original in a folder on your computer, with only the bucket and the recovery kit, no database or server (`openphotos recover`, [guide](./deploy-cloudflare.md#23-get-your-files-back-without-the-site)) | Available |

## 2. Encryption and keys

| Feature | Status |
|---|---|
| Every original, thumbnail, preview and video proxy is encrypted before it reaches the bucket (AES-256-GCM, a separate data key per object) | Available |
| Master key held by your server, with per-library keys derived from it | Available |
| Recovery kit shown once at setup and confirmed by typing part of it back | Available |
| A copy of every library key in the bucket, locked with the master key: checked before each upload and every 15 minutes, and shown on the storage page | Available |
| An encrypted database backup in the bucket every day, and sooner after a large upload or many edits, made by the server itself, with its state on the storage page | Available |
| Restoring it on any computer from the bucket and the recovery kit (`openphotos backup list / restore`) | Available |
| No presigned bucket URLs for user content: every file is decrypted and checked by the server on its way to you | Available |
| Replacing the master key from the settings page, with a new recovery kit and without uploading a photo again; both kits work until it is finished | Available |
| Repairing the keys from the bucket when the database host restored an older copy of the database | Available |
| Giving a library new keys and encrypting its files again | Planned |

This is encryption at rest with server-held keys. It protects your files from the storage provider and from anyone who only has the bucket. It does not protect them from whoever runs the server. The design is in [docs/design/encryption.md](./design/encryption.md) and has not yet been independently reviewed.

## 3. Accounts and people

| Feature | Status |
|---|---|
| Owner setup on first run, protected by a one-time setup token | Available |
| Sign in with email and password, or with a **passkey** (Face ID, Touch ID, Windows Hello, security keys) | Available |
| Invite people by link. Invites are single use and expire after 7 days by default | Available |
| Roles: **owner**, **admin** and **member**. Each has a library of their own, which only they see unless they share an album or the owner switches the shared library on | Available |
| **Shared library**, off by default: everyone the owner lets in sees and downloads everyone's photos, with or without where they were taken. People invited by sharing an album see only that album. Nobody can change or delete other people's photos | Available |
| Sessions with idle and absolute lifetimes. Sensitive actions require a sign-in less than 12 hours old | Available |
| **Forgot password?** on the sign-in page: a link by mail that works once, for one hour. Needs a mail server | Available |
| Password reset links created by the owner, for servers without mail | Available |
| Rate limits on sign-in and sharing | Available |
| Users list with paging for large teams | Planned |

## 4. Uploading

| Feature | Status |
|---|---|
| Upload many files at once from the picker, a whole folder, or by dragging onto the window | Available |
| Per-file and overall progress, speed and time left. Pause, resume, cancel and retry per file or for all | Available |
| **Resumable uploads**: dropped connections retry on their own. After a reload, select the same files again and only the missing parts are sent | Available |
| Built for **very large files**: chunked 8 MiB parts, streaming encryption on the server, up to 64 GiB per file by default | Available |
| Duplicate detection: a file already in your library is never uploaded twice | Available |
| Upload straight into an album, including a shared album you can add to | Available |
| Photos (JPEG, PNG, HEIC/HEIF, AVIF, WebP, TIFF), camera RAW files and videos (MP4, MOV, MTS, MXF, MPEG, MKV, AVI and more) | Available |
| Cinema RAW (Blackmagic RAW, RED R3D, Canon CRM, Nikon NEV) is stored, exported and downloaded as it is, without a preview | Available |
| Moving a library from the old browser-only version to the server, without losing names, dates, favorites or albums | Available |

## 5. Processing

| Feature | Status |
|---|---|
| Capture date, camera, lens and location read from EXIF/XMP, with sensible fallbacks when a file has no date | Available |
| Thumbnails in two sizes (about 10 KB and 30 KB WebP) plus a 2048 px preview. Orientation and colour handled | Available |
| **RAW support** (NEF, CR2/CR3, ARW, DNG, RAF, ORF, RW2 and more through LibRaw). Previews come from the embedded JPEG when possible, read in ranges so huge files are never fully loaded | Available |
| **RAW+JPEG pairs** detected and shown as one photo with a RAW badge. Both originals stay downloadable | Available |
| **Video**: probe, poster frame and a 720p H.264 proxy for smooth playback. Originals stay untouched | Available |
| Decoders run in a sandboxed subprocess with time and memory limits | Available |
| Failed items show why, with a **Retry** button | Available |
| Looking at what is in photos, on your own server, for the search by description. On by default; the owner sees progress and cost, can pause it, turn it off and delete what it stored | Available |
| **Suggested tags**: 134 things, scenes and activities that smart search sees in your own photos. Nothing gets a tag until you say so, and a "no" is remembered. Not suggested: words about people, and words that were too often wrong, such as "beach" | Available |
| **Text in photos** (OCR): signs, screenshots and documents are found by the words in them, and you can copy the text. Off until the owner turns it on; stored encrypted, and only for your own photos | Available |
| Face grouping (experimental, on by default). Everyone can turn it off for their own photos and delete what it stored; the owner for the whole server | Available |

## 6. Browsing and viewing

| Feature | Status |
|---|---|
| Photo grid built for libraries of 100,000+ photos. Only rows near the screen are on the page, and thumbnails load about one screen ahead, a few at a time | Available |
| Colour placeholders while thumbnails load. Fast scrolling skips photos you fly past | Available |
| Thumbnails cached permanently by the browser, and as encrypted copies on the server, so revisiting a screen is instant | Available |
| Viewer with the full preview, video playback, and keyboard navigation | Available |
| Keyboard shortcuts for browsing, selecting and acting on photos, listed by `?`; single-key ones can be turned off | Available |
| Jump to a date from the keyboard | Available |
| Search by file name, tag or album with `/` or Ctrl+K | Available |
| **Search by description** ("dog on a beach"): best matches first, weaker ones apart, with the filters | Available |
| People, places, albums, tags and dates in the search text ("Anna at the beach last summer") become filters on Enter, shown first and each easy to undo. English only | Available |
| **More like this** in the viewer: photos that look like the open one | Available |
| Favorites | Available |
| **Live updates**: new uploads and changes from other devices or people appear without reloading | Available |
| Justified timeline with day, month and year groups and a date scrubber | Available |
| Filter bar with live counts: date (years, months, a range, On this day), type, camera, lens, place, location (has or has not), orientation, file type, and who added it in shared albums | Available |
| Sort by date taken, date uploaded, name or size. Filters and sort are in the address, so a view can be bookmarked or reloaded | Available |
| **People** (experimental): photos grouped by the people in them, on your own server. Name, merge, hide or remove a person, answer suggestions, and correct wrong faces. On by default; can be turned off and deleted | Available |
| Who is in a photo, in the viewer, with boxes around the faces | Available |
| Filter by people: any of them, or all together, also in smart albums | Available |
| **Tags** of your own, on one photo or many, with completion. Rename, merge or delete them on the Tags page. Only you see them, also in shared albums | Available |
| Filter by tags: any of them, or all, also in smart albums | Available |
| List view with sortable, resizable columns, and a bento grid of mixed tile sizes. Selection, filters, the viewer and live updates work the same in every view | Available |
| Deep zoom for very large DSLR images, and an info panel | Available |
| Map of your photos, with clusters, the photos in view beside it and self-hosted map tiles | Available |
| Place names for your photos (country, region, city), worked out on your server, with a list of places, a page for each with visits and nearby places, names of your own and personal places such as home | Available |
| Setting, changing or removing the location of one or many photos: by place name, on the map, by coordinates, or the same as a photo taken around the same time. Photos without a location are listed by day, with a suggestion for each day. The original file is never changed | Available |
| Graph view connecting photos by date, place and people | Planned |

## 7. Organising

| Feature | Status |
|---|---|
| Select many photos by click, Shift-click range, long press on touch, or keyboard. Select all with Ctrl+A, confirmed with the number above 1,000 | Available |
| Bulk actions: favorite, add to album, remove from album, set cover, move in album order, download, move to Trash | Available |
| Albums: create, rename, set cover, delete (photos stay in the library), add photos | Available |
| A photo can be in many albums | Available |
| Add to an album by dragging photos onto it in the sidebar, or from the selection bar or viewer | Available |
| Album filter with counts, combined with the other filters | Available |
| Manual order inside an album, by dragging, buttons or keyboard | Available |
| **Trash** with **Undo**, restore, delete forever and empty trash. Items are deleted for good after 30 days by default | Available |
| How far the server is from its database and bucket, on the storage page. On Cloudflare also where it runs, and a setting that moves it | Available |
| Storage meter: space used by originals, previews and trash, plus photo and video counts. Server totals for the owner | Available |
| Automatic cleanup of leftover files in the bucket | Available |
| Correct the date and time of one or many photos | Available |
| **Similar photos**: nearly identical photos, with a suggestion which to keep, and with smart search also similar shots of one scene. A side-by-side compare enlarges the same spot of both to full resolution. You choose; the others go to the Trash only after you confirm | Available |
| **Smart albums**: save the current filter under a name. New photos that match show up on their own. Only you see them | Available |

## 8. Sharing

Everyone needs an account to see anything. There are no public links.

| Feature | Status |
|---|---|
| **Share a whole album by email address** | Available |
| Someone with an account gets the album at once, under **Shared with me** | Available |
| A new email gets a sign-up link that only creates an account with that email. The album appears after they sign in. The link can be emailed for you, or copied and sent yourself | Available |
| Two roles: **Can view** (see and download) and **Can add photos** (also upload into the album and arrange its order, ideal for colleagues and events) | Available |
| See who has access, change roles, remove people. Removal takes effect immediately | Available |
| People you share with see only that album, never the rest of your library | Available |
| Optional email notifications through your own SMTP server or Cloudflare's, with a test mail for the owner | Available |
| Share a single photo to another app with the system share sheet | Available |
| Where a photo was taken is hidden from the other people in a shared album: photo info, map, filters and counts | Available |
| The location is removed from files other people download from a shared album, without touching the picture or your original. Each person chooses to include it for their own photos; files it can't be removed from are held back unless they allow it | Available |
| Remove other metadata (camera, date) from shared downloads; private zones | Planned |

## 9. Downloading and getting out

| Feature | Status |
|---|---|
| **Download original**: the exact file you uploaded, byte for byte | Available |
| Download a selection or a whole album as **one ZIP**. It streams, so albums of many gigabytes work, with no compression and untouched files | Available |
| RAW+JPEG pairs download both files | Available |
| **Export** everything, an album or a selection: your untouched originals, with a JSON and an XMP file for each photo (date, place, favorite, tags, your corrections, and the names of people and the text in photos if you ask for them) and a file per album, in ZIP parts of a size you pick. Each part works on its own and can be downloaded again | Available |
| **Import** an OpenPhotos export, or a folder of photos with XMP files: favorites, tags (also the keywords other programs put into XMP files), corrected dates and places, and albums with their order and cover come back. Photos you already have are not uploaded again, and an interrupted import can be run again | Available |

## 10. Connecting Claude

| Feature | Status |
|---|---|
| Connect Claude (web, desktop, phone or Claude Code) to your own photos, by signing in to your server. No keys to copy | Available |
| Claude can search by description, people, albums, places, dates and tags, look at pictures, and give you a link to an original that works for ten minutes. It sees what you see, and nothing of other people's libraries | Available |
| Claude can look into a video, first at moments of all of it and then closer, and give you a clip of up to a minute, small or in the original quality, as a link that works for ten minutes. Only the needed part of a large video is read | Available |
| If you allow it, Claude can make albums, put your photos into albums and take them out, and set favorites and tags, up to 200 photos at a time. It says what it changed, and you can undo it. An album that others see changes only when the call says that you know | Available |
| It can't delete photos, share albums, upload, or change accounts and settings | Available |
| See what is connected and when it was last used, and disconnect it at once. The owner can switch it off for everybody | Available |

Pictures that Claude looks at are sent to Anthropic, the company behind it. How it is kept safe: [docs/design/connecting-agents.md](./design/connecting-agents.md).

## 11. Privacy and quality

| Feature | Status |
|---|---|
| The web app makes no requests to third parties: fonts are self-hosted and a strict Content Security Policy is in place | Available |
| Accessible: keyboard navigation throughout, screen reader labels, 44 px touch targets, reduced motion respected. Tested with axe | Available |
| Works in Chrome, Edge, Firefox and Safari, on desktop and phone | Available |
| Ready for translation (English first) | Available |
| Light and dark theme, following the device or chosen in each browser; the map too | Available |
| Install it on a phone, tablet or computer as an app of its own. Without a connection it opens and says so; no photo is stored for offline use | Available |
| Every change runs unit, integration and browser tests on Chromium, Firefox and WebKit, plus a full-stack test against the real Docker deployment | Available |
| Third-party licence notices and a GPL source offer for bundled codecs | Available |
| External security and cryptography review | Planned, before v1.0 |
