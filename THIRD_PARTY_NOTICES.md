# Third-party notices

OpenPhotos distributes the runtime dependencies below. Version ranges are the ones declared in the `dependencies` section of `package.json`; exact installed versions are pinned in `package-lock.json`.

| Package | Version range | License | Homepage |
|---|---|---|---|
| `react` | ^19.2.8 | MIT | https://react.dev/ |
| `react-dom` | ^19.2.8 | MIT | https://react.dev/ |
| `react-router` | ^8.5.5 | MIT | https://github.com/remix-run/react-router |
| `i18next` | ^27.2.16 | MIT | https://www.i18next.com |
| `react-i18next` | ^18.0.4 | MIT | https://www.i18next.com/react |
| `i18next-icu` | ^2.7.1 | MIT | https://github.com/i18next/i18next-icu |
| `intl-messageformat` | ^12.2.2 | BSD-3-Clause | https://github.com/formatjs/formatjs |
| `@fontsource-variable/manrope` | ^5.3.2 | OFL-1.1 (SIL Open Font License 1.1) | https://fontsource.org/fonts/manrope |
| `better-auth` (the browser client `better-auth/client` and its admin plugin; brings `@better-fetch/fetch` and `nanostores`, MIT) | ^1.7.31 | MIT | https://better-auth.com/ |
| `@better-auth/passkey` (the passkey client plugin; brings `@simplewebauthn/browser`, MIT) | ^1.7.31 | MIT | https://better-auth.com/ |
| `thumbhash` (decodes the tile placeholders the server computes) | ^0.1.1 | MIT | https://github.com/evanw/thumbhash |

## Fonts

| Font | License | Homepage |
|---|---|---|
| `Manrope` (via `@fontsource-variable/manrope`, self-hosted) | SIL Open Font License 1.1 | https://fonts.google.com/specimen/Manrope |

The Open Font License 1.1 text is available at https://openfontlicense.org/. The font files are copied from the `@fontsource-variable/manrope` package, which carries the Manrope Project's copyright notice (2019 The Manrope Project Authors).

## Server (Python)

Runtime dependencies of the self-hosted server, declared in `server/pyproject.toml` (`dependencies`); exact versions are pinned in `server/uv.lock`. Transitive dependencies of these packages (for example Starlette and Pydantic) are not yet listed one by one; the generated license bundle planned for the server image (OP-021) is meant to cover them. `cryptography` is listed with what its wheels bundle because it was added for encryption at rest (OP-018).

| Package | License | Homepage |
|---|---|---|
| `fastapi` | MIT | https://fastapi.tiangolo.com/ |
| `uvicorn` | BSD-3-Clause | https://www.uvicorn.org/ |
| `pydantic-settings` | MIT | https://github.com/pydantic/pydantic-settings |
| `sqlalchemy` | MIT | https://www.sqlalchemy.org/ |
| `psycopg` | LGPL-3.0-only (used as a library, unmodified) | https://www.psycopg.org/ |
| `alembic` | MIT | https://alembic.sqlalchemy.org/ |
| `aiobotocore` (S3 adapter, OP-014; brings `botocore`, `aiohttp` and `aioitertools`: Apache-2.0, Apache-2.0, MIT) | Apache-2.0 | https://github.com/aio-libs/aiobotocore |
| `gcloud-aio-storage` (GCS adapter, OP-015; async JSON-API client on aiohttp) | MIT | https://github.com/talkiq/gcloud-aio |
| `gcloud-aio-auth` (dependency of `gcloud-aio-storage`; service-account and Application Default Credentials) | MIT | https://github.com/talkiq/gcloud-aio |
| `aiofiles` (dependency of `gcloud-aio-storage`) | Apache-2.0 | https://github.com/Tinche/aiofiles |
| `pyjwt` (dependency of `gcloud-aio-auth`; signs the service-account token request) | MIT | https://github.com/jpadilla/pyjwt |
| `tenacity` (dependency of `gcloud-aio-auth`; token refresh retries) | Apache-2.0 | https://github.com/jd/tenacity |
| `chardet` (dependency of `gcloud-aio-auth`; version 7.7.0 declares the 0BSD licence in its metadata, verify on upgrade) | 0BSD | https://github.com/chardet/chardet |
| `cryptography` (AES-256-GCM and HKDF for encryption at rest; its binary wheels statically link OpenSSL, Apache-2.0) | Apache-2.0 OR BSD-3-Clause | https://cryptography.io/ |
| `cffi` (dependency of `cryptography`) | MIT-0 | https://cffi.readthedocs.io/ |
| `pycparser` (dependency of `cffi`) | BSD-3-Clause | https://github.com/eliben/pycparser |
| `pyvips` (thumbnails, previews and perceptual hashes, OP-026; binds the libvips shared library, which the Docker image installs from Debian; see below and `docs/design/codecs.md`) | MIT | https://github.com/libvips/pyvips |
| `rawpy` (RAW development and embedded-preview extraction, OP-027; the wheel bundles LibRaw, see below and `docs/design/codecs.md` section 7) | MIT | https://github.com/letmaik/rawpy |
| `numpy` (dependency of `rawpy`; arrays only) | BSD-3-Clause (the wheel also bundles OpenBLAS and libgfortran under their own permissive licences; see its `LICENSES_bundled.txt`) | https://numpy.org/ |
| `pyvips-binary` (Windows development only, in the `dev` group; wheel that bundles libvips 8.18 and its codecs; never installed in the image) | LGPL-3.0-or-later | https://github.com/kleisauke/pyvips-binary |

Native components of the server image (Debian packages, dynamically linked, not Python packages). Versions are written to `/usr/share/openphotos-native-components.txt` in the image. Findings and patent notes: `docs/design/codecs.md`.

| Component | License | Used for | Homepage |
|---|---|---|---|
| `libvips` | LGPL-2.1-or-later | decode, resize and WebP encode of images | https://www.libvips.org/ |
| `libheif` | LGPL-3.0-or-later | HEIF/HEIC/AVIF container reading (decode only) | https://github.com/strukturag/libheif |
| `libde265` | LGPL-3.0-or-later | HEVC decoding for HEIC (patent note in `docs/design/codecs.md`) | https://github.com/strukturag/libde265 |
| `dav1d` | BSD-2-Clause | AV1 decoding for AVIF | https://code.videolan.org/videolan/dav1d |
| `libaom` | BSD-2-Clause with the AOMedia patent licence | AV1 decoding for AVIF (fallback) | https://aomedia.googlesource.com/aom/ |
| `libjpeg-turbo` | IJG, BSD-3-Clause and zlib | JPEG decoding | https://libjpeg-turbo.org/ |
| `libwebp` | BSD-3-Clause | WebP decoding and encoding | https://developers.google.com/speed/webp |
| `libpng` | libpng-2.0 | PNG decoding | http://www.libpng.org/pub/png/libpng.html |
| `libtiff` | libtiff (BSD-like) | TIFF decoding | https://libtiff.gitlab.io/libtiff/ |
| `giflib` or `libnsgif` | MIT | GIF decoding | https://giflib.sourceforge.net/ |
| `glib`, `lcms2`, `libexif`, `orc` | LGPL-2.1-or-later, MIT, LGPL-2.1-or-later, BSD-2-Clause | libvips dependencies (colour management, utilities) | https://www.libvips.org/install.html |
| `LibRaw` (inside the `rawpy` wheel as a shared library, built without the GPL demosaic packs and without RawSpeed; OP-027) | LGPL-2.1-only terms chosen from the LGPL-2.1 / CDDL-1.0 dual licence (the wheel ships the LGPL-2.1 text as `LICENSE.LibRaw`) | RAW demosaicing and thumbnail extraction | https://www.libraw.org/ |

Not installed, on purpose: `x265` (GPL-2.0-or-later, an HEVC encoder), `libaom` and `rav1e` encoder plugins, ImageMagick. The server never encodes HEIC or AVIF.

Video (OP-028). Debian's `ffmpeg` package is installed in the image and run **only as a separate executable** (one `ffprobe` or `ffmpeg` process per call, no linking); the server's own code is not a combined work with it. The Debian build is a GPL build (`--enable-gpl --enable-version3`), so the binary as a whole is GPL-3.0-or-later. Distributing the image conveys these packages as object code: their source is the Debian 13 source packages of the versions listed in `/usr/share/openphotos-native-components.txt` (`apt-get source ffmpeg x264 x265`), and each package's licence text stays in `/usr/share/doc/<package>/copyright`. Analysis, patent notes and the LGPL-only alternative: `docs/design/codecs.md` section 6.

| Component | License | Used for | Homepage |
|---|---|---|---|
| `ffmpeg` and `ffprobe` (Debian 13, 7.1 series; libavformat, libavcodec, libavfilter, libswscale, libswresample, libavutil) | GPL-3.0-or-later as built by Debian (the source files are LGPL-2.1-or-later and GPL-2.0-or-later) | probing videos, one poster frame, H.264/AAC proxies; decodes HEVC and other source codecs | https://ffmpeg.org/ |
| `x264` (`libx264`) | GPL-2.0-or-later | H.264 encoder for the proxy (patent note in `docs/design/codecs.md`) | https://www.videolan.org/developers/x264.html |
| `x265` (`libx265`) | GPL-2.0-or-later | linked into Debian's ffmpeg, never invoked by OpenPhotos | https://www.videolan.org/developers/x265.html |
| `zimg` (`libzimg`) | WTFPL-2.0 | colour conversion and HDR tone mapping of poster frames and proxies | https://github.com/sekrit-twc/zimg |
| Other codec and filter libraries Debian links into ffmpeg (`libvpx`, `libaom`, `dav1d`, `libopus`, `libmp3lame`, ...) | BSD-3-Clause, BSD-2-Clause, LGPL-2.1-or-later (per package) | decoding source files | listed in `/usr/share/openphotos-native-components.txt` |


Development-only tools in the `dev` dependency group (pytest, ruff, pyright, httpx, moto) are not distributed and are not listed.

## Auth service (Node)

Runtime dependencies of the auth service, declared in `auth/package.json` (`dependencies`); exact versions are pinned in `auth/package-lock.json`. `scripts/check-notices.mjs` checks this list as well. Of the packages these bring in, all are MIT-licensed except `pg-int8` and `split2` (ISC, dependencies of `pg`) and, through `@better-auth/passkey`, `asn1js` (BSD-3-Clause), `reflect-metadata` (Apache-2.0) and `tslib` (0BSD), checked against `auth/package-lock.json` for this release; verify again on upgrades.

| Package | Version range | License | Homepage |
|---|---|---|---|
| `better-auth` (sign-in, sessions, admin plugin; brings `@better-auth/core`, `@better-auth/utils`, `better-call`, `kysely`, `jose`, `@noble/hashes`, `@noble/ciphers`, `defu`, `nanostores`, `@better-fetch/fetch`, all MIT) | ^1.7.31 | MIT | https://better-auth.com/ |
| `pg` (Postgres client; brings `pg-pool`, `pg-protocol`, `pg-types`, MIT, and `pg-int8`, `split2`, ISC) | ^8.23.1 | MIT | https://node-postgres.com/ |
| `@node-rs/argon2` (argon2id password hashing; prebuilt native packages such as `@node-rs/argon2-linux-x64-gnu`, MIT, built from the RustCrypto `argon2` crate, MIT OR Apache-2.0, verify) | ^2.2.2 | MIT | https://github.com/napi-rs/node-rs |
| `zod` (request validation) | ^4.6.7 | MIT | https://zod.dev/ |
| `@better-auth/passkey` (passkeys; brings `@simplewebauthn/server` and `@simplewebauthn/browser`, MIT, which bring `@peculiar/x509` and the `@peculiar/asn1-*` packages, `@levischuck/tiny-cbor`, `@hexagon/base64`, `tsyringe`, `pvtsutils`, `pvutils`, all MIT, `asn1js`, BSD-3-Clause, `reflect-metadata`, Apache-2.0, and `tslib`, 0BSD) | ^1.7.31 | MIT | https://better-auth.com/docs/plugins/passkey |

Development-only tools in the auth service's `devDependencies` (TypeScript, Vitest, oxlint, `@types/*`) are not used at run time and are not in the image. Vitest is also an optional peer dependency of `better-auth`, so npm marks it `devOptional` and a plain `npm ci --omit=dev` install would still contain `vitest`, `vite` and their dependencies (among them `lightningcss`, MPL-2.0); `auth/Dockerfile` removes them with `auth/scripts/prune-production.mjs`, and the build fails if they are still present.

## Container images

The images built from this repository (`compose.yml`; nothing is published yet) contain, besides the packages above:

| Component | License | Where | Homepage |
|---|---|---|---|
| Caddy 2.11 (official image, Alpine Linux base) | Apache-2.0 (Alpine packages: their own licenses, in the image) | `proxy` (`deploy/web/Dockerfile`) | https://caddyserver.com/ |
| Node.js 24 (official image, Debian 13 base) | MIT, with the licenses of its bundled dependencies (Debian packages: `/usr/share/doc/*/copyright`) | `auth` | https://nodejs.org/ |
| Python 3.12 (official image, Debian 13 base) | PSF-2.0 (Debian packages: `/usr/share/doc/*/copyright`) | `server` | https://www.python.org/ |
| PostgreSQL 16 client tools (`postgresql-client-16`, `libpq5` from apt.postgresql.org) | PostgreSQL License | `server` (`pg_dump`, `pg_restore` for backups) | https://www.postgresql.org/ |

Third-party images used unchanged: `pgvector/pgvector` (PostgreSQL License; pgvector is PostgreSQL License) for `db`, and `chrislusf/seaweedfs` (Apache-2.0) for the optional `seaweedfs` service.

## Not listed

Development-only tools in `devDependencies` (for example Vite, TypeScript, oxlint and the `@types/*` packages) are used to build and check the project. They are not distributed with OpenPhotos and are not listed here.

When a package is added to `dependencies`, add a row above. `scripts/check-notices.mjs` runs in CI and fails if a runtime dependency is missing from this file.
