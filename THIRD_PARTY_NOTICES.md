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
| `maplibre-gl` (draws the map, OP-045; loaded on the map page only. Its bundle contains `@mapbox/tiny-sdf` and `@mapbox/unitbezier`, BSD-2-Clause; `@mapbox/vector-tile` and `pbf`, BSD-3-Clause; `@mapbox/point-geometry`, `@maplibre/geojson-vt`, `@maplibre/maplibre-gl-style-spec`, `earcut`, `kdbush`, `potpack`, `quickselect` and `tinyqueue`, ISC; `@maplibre/mlt`, MIT OR Apache-2.0; `@maplibre/vt-pbf`, `bidi-js`, `gl-matrix`, `murmurhash-js`, `zustand` and `@mapbox/jsonlint-lines-primitives`, MIT) | ^6.23.1 | BSD-3-Clause | https://maplibre.org/ |
| `pmtiles` (reads the map tile archives with byte ranges; brings `fflate`, MIT) | ^4.5.0 | BSD-3-Clause | https://github.com/protomaps/PMTiles |
| `supercluster` (groups the photos on the map; brings `kdbush`, ISC) | ^9.1.0 | ISC | https://github.com/mapbox/supercluster |

## Fonts

| Font | License | Homepage |
|---|---|---|
| `Manrope` (via `@fontsource-variable/manrope`, self-hosted) | SIL Open Font License 1.1 | https://fonts.google.com/specimen/Manrope |

The Open Font License 1.1 text is available at https://openfontlicense.org/. The font files are copied from the `@fontsource-variable/manrope` package, which carries the Manrope Project's copyright notice (2019 The Manrope Project Authors).

## Cloudflare Worker

Runtime dependencies of the edge Worker, declared in `cloudflare/package.json` (`dependencies`); exact versions are pinned in `cloudflare/package-lock.json`.

| Package | Version | License | Homepage |
|---|---|---|---|
| `pg` (reads the job queue; brings `pg-cloudflare`, `pg-connection-string`, `pg-pool`, `pg-protocol`, `pg-types`, `postgres-array`, `postgres-bytea`, `postgres-date`, `postgres-interval`, `pgpass` and `xtend`, MIT, and `pg-int8` and `split2`, ISC) | 8.23.1 | MIT | https://node-postgres.com/ |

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
| `numpy` (arrays: pixels for `rawpy`, vectors and their comparison for people) | BSD-3-Clause (the wheel also bundles OpenBLAS and libgfortran under their own permissive licences; see its `LICENSES_bundled.txt`) | https://numpy.org/ |
| `onnxruntime` (runs the models of smart search, people and text in photos on the processor; brings `flatbuffers`, Apache-2.0, and `protobuf`, BSD-3-Clause; the wheel's own `ThirdPartyNotices.txt` lists what it bundles) | MIT | https://onnxruntime.ai/ |
| `tokenizers` (splits a search text into tokens; its declared dependency `huggingface-hub`, for downloads, is not installed) | Apache-2.0 | https://github.com/huggingface/tokenizers |
| `pyvips-binary` (Windows development only, in the `dev` group; wheel that bundles libvips 8.18 and its codecs; never installed in the image) | LGPL-3.0-or-later | https://github.com/kleisauke/pyvips-binary |

Model files of smart search, people and text in photos. They are not part of this repository or of an image: a server that uses the features fetches them once from the address pinned in `server/src/openphotos/ml/manifest.json`, checks size and SHA-256, and keeps them in its own bucket.

| Model | License | Used for | What is publicly known about its training data | Homepage |
|---|---|---|---|---|
| SigLIP base patch16-224 (Google; ONNX conversion and int8 version by Xenova) with its tokenizer | Apache-2.0 | comparing pictures with a text | Pictures with their captions from the web, the English part of the WebLI dataset. Google has not published the dataset | https://huggingface.co/google/siglip-base-patch16-224 |
| YuNet `face_detection_yunet_2023mar` (OpenCV Zoo, Shiqi Yu and others) | MIT | finding faces | The authors' [training code](https://github.com/ShiqiYu/libfacedetection.train) uses WIDER FACE: photos from the web with the faces marked, published for research | https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet |
| SFace `face_recognition_sface_2021dec` (OpenCV Zoo, Yaoyao Zhong and others) | Apache-2.0 | comparing faces | The OpenCV Zoo does not say. The authors' [training code](https://github.com/zhongyy/SFace) names three public collections of faces from the web; one, MS1MV2, derives from MS-Celeb-1M, which Microsoft took offline in 2019 after criticism that the people in it had not agreed | https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface |
| PP-OCRv6 tiny detection (`PP-OCRv6_tiny_det_onnx`, PaddlePaddle Authors) | Apache-2.0 | finding the lines of text in a photo | The model's page does not say | https://huggingface.co/PaddlePaddle/PP-OCRv6_tiny_det_onnx |
| PP-OCRv6 small recognition (`PP-OCRv6_small_rec_onnx`, PaddlePaddle Authors) with its list of letters | Apache-2.0 | reading a line of text | The same | https://huggingface.co/PaddlePaddle/PP-OCRv6_small_rec_onnx |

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

Not installed, on purpose: the libheif encoder plugins (`libheif-plugin-x265`, `-aomenc`, `-rav1e`, `-svtenc`) and the `imagemagick` package; CI fails if one appears (`scripts/image-inventory.sh`). The server never encodes HEIC or AVIF. Two things in the image are easy to miss: `libvips42t64` depends on ImageMagick's `libmagickcore`, poppler, librsvg and others, among them GPL-2.0-or-later and GPL-3.0-or-later libraries (`libfftw3`, `libimagequant`, `liblqr`, `libpoppler`), and a second copy of LibRaw (Debian's `libraw23t64`, LGPL-2.1 or CDDL-1.0, used only by ImageMagick). All are dynamically linked system packages with their licence files in `/usr/share/doc/<package>/copyright`; see `docs/design/codecs.md` section 9.4.

Video (OP-028). Debian's `ffmpeg` package is installed in the image and run **only as a separate executable** (one `ffprobe` or `ffmpeg` process per call, no linking); the server's own code is not a combined work with it. The Debian build is a GPL build (`--enable-gpl`, without `--enable-version3` and without `--enable-nonfree`, verified in the published-image inventory), so the binary as a whole is GPL-2.0-or-later. Distributing the image conveys these packages as object code: their source is the Debian 13 source packages of the versions listed in `/usr/share/openphotos-native-components.txt` (`apt-get source ffmpeg x264 x265`), and each package's licence text stays in `/usr/share/doc/<package>/copyright`. Analysis, patent notes and the LGPL-only alternative: `docs/design/codecs.md` section 6.

| Component | License | Used for | Homepage |
|---|---|---|---|
| `ffmpeg` and `ffprobe` (Debian 13, 7.1 series; libavformat, libavcodec, libavfilter, libswscale, libswresample, libavutil) | GPL-2.0-or-later as built by Debian (the source files are LGPL-2.1-or-later and GPL-2.0-or-later) | probing videos, one poster frame, H.264/AAC proxies; decodes HEVC and other source codecs | https://ffmpeg.org/ |
| `x264` (`libx264`) | GPL-2.0-or-later | H.264 encoder for the proxy (patent note in `docs/design/codecs.md`) | https://www.videolan.org/developers/x264.html |
| `x265` (`libx265`) | GPL-2.0-or-later | linked into Debian's ffmpeg (a hard dependency of `libavcodec61`, so it cannot be removed without replacing ffmpeg), never invoked by OpenPhotos | https://www.videolan.org/developers/x265.html |
| `zimg` (`libzimg`) | WTFPL-2.0 | colour conversion and HDR tone mapping of poster frames and proxies | https://github.com/sekrit-twc/zimg |
| Other codec and filter libraries Debian links into ffmpeg (`libvpx`, `libaom`, `dav1d`, `libopus`, `libmp3lame`, ...) | BSD-3-Clause, BSD-2-Clause, LGPL-2.1-or-later (per package) | decoding source files | listed in `/usr/share/openphotos-native-components.txt` |


The ffmpeg build in the published image is recorded in the image itself, in `/usr/share/openphotos-native-components.txt` (package versions, the `ffmpeg version` line and the full `configuration:` line), and in CI: the `Image inventory` workflow (`.github/workflows/image-inventory.yml`) stores `ffmpeg -version`, `-buildconf`, `-encoders`, `-decoders`, the package list with each package's licence fields and the Python licence metadata as build artifacts. For the Debian 13 image built on 2026-12-21 the ffmpeg is `7:7.1.6-0+deb13u1`, configured with `--enable-gpl` and, among others, `--enable-libx264 --enable-libx265 --enable-libvpx --enable-libaom --enable-libdav1d --enable-libopus --enable-libmp3lame --enable-libzimg --enable-gnutls` (no `--enable-version3`, no `--enable-nonfree`; the native `aac` encoder is used for AAC).

Wheels in the Python environment that bundle native libraries: `rawpy` (LibRaw 0.22.0 as `rawpy.libs/libraw_r-*.so`, with JasPer, libjpeg-turbo, Little CMS and libgomp: LGPL-2.1 or CDDL-1.0, JasPer-2.0, IJG and BSD-3-Clause, MIT, GPL-3.0 with the GCC Runtime Library Exception), `psycopg-binary` (libpq, OpenSSL 3, Cyrus SASL, MIT Kerberos, OpenLDAP, libxcrypt, keyutils), `numpy` (OpenBLAS) and `cryptography` (statically linked OpenSSL). Their licence files stay in the wheels' `*.dist-info` directories.

Development-only tools in the `dev` dependency group (pytest, ruff, pyright, httpx, moto) are not distributed and are not listed.

### Map data and map assets (bundled in the server image, OP-044)

| Asset | License | Notes |
|---|---|---|
| Basemap tiles in `server/assets/maps/world.pmtiles` (zoom 0-5 cut of a Protomaps basemap build, schema 4.15.2, from 2026-12-21, cut with `scripts/build_world_basemap.py`) | Map data: Open Database License 1.0 (ODbL). Attribution required: **(c) OpenStreetMap contributors**, shown on the map and returned by `GET /api/maps`. The build also contains Natural Earth data (public domain). | Data (c) OpenStreetMap contributors, https://www.openstreetmap.org/copyright, ODbL text at https://opendatacommons.org/licenses/odbl/1-0/. Protomaps basemap build (https://protomaps.com/, schema and tools BSD-3-Clause), Natural Earth (https://www.naturalearthdata.com/, public domain). The archive is an unmodified subset of the tiles. Extracts an owner adds under `maps/` carry their own attribution. |
| Glyphs in `server/assets/maps/fonts/` (`Noto Sans Regular` and `Noto Sans Medium`, protobuf glyph ranges for the Latin, Greek and Cyrillic blocks, Latin Extended Additional and General Punctuation) | SIL Open Font License 1.1 (text: `server/assets/maps/fonts/OFL.txt`) | Copyright 2022 The Noto Project Authors (https://github.com/notofonts). Glyph files from https://github.com/protomaps/basemaps-assets at commit `028c18f713baecad011301ff7a69acc39bcc2ae7`, generated with maplibre/font-maker. The fonts are not sold on their own and keep their names. |

### Place names (bundled in the server image, OP-025 and OP-046)

| Asset | License | Source and notes |
|---|---|---|
| Gazetteer in `server/assets/places/places.bin` (countries, regions, and places with 500 people or more, with their alternate names; dump of 2026-12-20) | Creative Commons Attribution 4.0 International (CC BY 4.0), https://creativecommons.org/licenses/by/4.0/. Attribution required: **Place names from GeoNames**, returned by `GET /api/places` for display with the names. | Data (c) GeoNames, https://www.geonames.org/, files `cities500.zip`, `admin1CodesASCII.txt` and `countryInfo.txt`. Changed: selected, normalised for search and packed with `scripts/build_gazetteer.py`; sources and checksums in `server/assets/places/places.json`. |

The PMTiles format reader and MapLibre are client-side (OP-045) and will be listed with the client dependencies when they are added.

## Auth service (Node)

Runtime dependencies of the auth service, declared in `auth/package.json` (`dependencies`); exact versions are pinned in `auth/package-lock.json`. `scripts/check-notices.mjs` checks this list as well. Of the packages these bring in, all are MIT-licensed except `pg-int8` and `split2` (ISC, dependencies of `pg`) and, through `@better-auth/passkey`, `asn1js` (BSD-3-Clause), `reflect-metadata` (Apache-2.0) and `tslib` (0BSD), checked against `auth/package-lock.json` for this release; verify again on upgrades.

| Package | Version range | License | Homepage |
|---|---|---|---|
| `better-auth` (sign-in, sessions, admin plugin; brings `@better-auth/core`, `@better-auth/utils`, `better-call`, `kysely`, `jose`, `@noble/hashes`, `@noble/ciphers`, `defu`, `nanostores`, `@better-fetch/fetch`, all MIT) | ^1.7.31 | MIT | https://better-auth.com/ |
| `pg` (Postgres client; brings `pg-pool`, `pg-protocol`, `pg-types`, MIT, and `pg-int8`, `split2`, ISC) | ^8.23.1 | MIT | https://node-postgres.com/ |
| `@node-rs/argon2` (argon2id password hashing; prebuilt native packages such as `@node-rs/argon2-linux-x64-gnu`, MIT, built from the RustCrypto `argon2` crate, MIT OR Apache-2.0, verify) | ^2.2.2 | MIT | https://github.com/napi-rs/node-rs |
| `zod` (request validation) | ^4.6.7 | MIT | https://zod.dev/ |
| `@better-auth/passkey` (passkeys; brings `@simplewebauthn/server` and `@simplewebauthn/browser`, MIT, which bring `@peculiar/x509` and the `@peculiar/asn1-*` packages, `@levischuck/tiny-cbor`, `@hexagon/base64`, `tsyringe`, `pvtsutils`, `pvutils`, all MIT, `asn1js`, BSD-3-Clause, `reflect-metadata`, Apache-2.0, and `tslib`, 0BSD) | ^1.7.31 | MIT | https://better-auth.com/docs/plugins/passkey |
| `@better-auth/mcp`, `@better-auth/oauth-provider` (the sign-in for connected apps: OAuth 2.1 with PKCE) | ^1.7.31 | MIT | https://better-auth.com/docs/plugins/mcp |
| `@better-auth/cimd` (reads the description an app gives of itself) | ^1.7.31 | MIT | https://better-auth.com/ |

Development-only tools in the auth service's `devDependencies` (TypeScript, Vitest, oxlint, `@types/*`) are not used at run time and are not in the image. Vitest is also an optional peer dependency of `better-auth`, so npm marks it `devOptional` and a plain `npm ci --omit=dev` install would still contain `vitest`, `vite` and their dependencies (among them `lightningcss`, MPL-2.0); `auth/Dockerfile` removes them with `auth/scripts/prune-production.mjs`, and the build fails if they are still present.

## Container images

The images built from this repository (`compose.yml`; nothing is published yet) contain, besides the packages above:

| Component | License | Where | Homepage |
|---|---|---|---|
| Caddy 2.11 (official image, Alpine Linux base) | Apache-2.0 (Alpine packages: their own licenses, in the image) | `proxy` (`deploy/web/Dockerfile`) | https://caddyserver.com/ |
| Node.js 24 (official image, Debian 13 base) | MIT, with the licenses of its bundled dependencies (Debian packages: `/usr/share/doc/*/copyright`) | `auth` | https://nodejs.org/ |
| Python 3.12 (official image, Debian 13 base) | PSF-2.0 (Debian packages: `/usr/share/doc/*/copyright`) | `server` | https://www.python.org/ |
| PostgreSQL 16, 17 and 18 client tools (`postgresql-client-16`, `-17`, `-18`, `libpq5` from apt.postgresql.org) | PostgreSQL License | `server` (`pg_dump`, `pg_restore` for backups) | https://www.postgresql.org/ |

Third-party images used unchanged: `pgvector/pgvector` (PostgreSQL License; pgvector is PostgreSQL License) for `db`, and `chrislusf/seaweedfs` (Apache-2.0) for the optional `seaweedfs` service.

## Licences of bundled codecs: texts and source offer

Operators' summary: [docs/self-hosting.md](./docs/self-hosting.md#licences-of-bundled-codecs). Analysis, the inventory table and the patent notes: [docs/design/codecs.md](./docs/design/codecs.md) section 9. Nothing in this repository is legal advice.

**Licence texts.** These licences require their text to accompany the binaries, and it does: the images keep each Debian package's `/usr/share/doc/<package>/copyright` and the full texts in `/usr/share/common-licenses/` (GPL-2, GPL-3, LGPL-2.1, LGPL-3, Apache-2.0, MPL-2.0 and others). The Python wheels keep theirs in `*.dist-info`. Online: GPL-2.0 https://www.gnu.org/licenses/old-licenses/gpl-2.0.txt, GPL-3.0 https://www.gnu.org/licenses/gpl-3.0.txt, LGPL-2.1 https://www.gnu.org/licenses/old-licenses/lgpl-2.1.txt, LGPL-3.0 https://www.gnu.org/licenses/lgpl-3.0.txt, CDDL-1.0 https://opensource.org/license/cddl-1-0.

The two permissive codec licences for the AV1 decoders in the image:

```
dav1d: BSD-2-Clause. Copyright (c) 2018-2019, VideoLAN and dav1d authors. All rights reserved.
libaom: BSD-2-Clause plus the AOMedia Patent License 1.0.
        Copyright (c) 2016, Alliance for Open Media. All rights reserved.

Redistribution and use in source and binary forms, with or without modification, are permitted
provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this list of conditions
   and the following disclaimer.
2. Redistributions in binary form must reproduce the above copyright notice, this list of
   conditions and the following disclaimer in the documentation and/or other materials provided
   with the distribution.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND ANY EXPRESS OR
IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND
FITNESS FOR A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR
CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE,
DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER
IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT
OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

The AOMedia Patent License 1.0 is at https://aomedia.org/license/patent-license/. The other BSD, MIT, IJG, zlib and similar licences of the libraries in the images (libvpx, opus, libwebp, libjpeg-turbo, libpng, lcms2, OpenSSL and so on) are in their packages' copyright files, which the images keep.

**Written offer of source code for the server image.** The text below is `server/docker/SOURCE-OFFER.txt`, which the image installs as `/usr/share/doc/openphotos/SOURCE-OFFER.txt`. `scripts/check-notices.mjs` fails if the two differ.

```
OpenPhotos server image: written offer of source code
=====================================================

This image contains free software that is licensed under the GNU General Public License
(GPL), the GNU Lesser General Public License (LGPL) and similar licences. Among others:

  * ffmpeg and ffprobe (as built by Debian: GPL-3.0-or-later), with libx264 and libx265
    (GPL-2.0-or-later) and other codec libraries linked into it;
  * libheif, libde265 (LGPL-3.0-or-later), libvips, glib and other LGPL libraries;
  * LibRaw (LGPL-2.1 or CDDL-1.0), bundled as a shared library in the "rawpy" Python wheel;
  * psycopg (LGPL-3.0), and the other Debian packages of the base image.

Nothing in this image has been modified by the OpenPhotos project. The Debian packages are
installed unchanged from Debian 13 ("trixie"); the Python packages are installed unchanged
from PyPI at the versions in server/uv.lock.

1. Where the licence texts are
   Each Debian package's licence terms are in /usr/share/doc/<package>/copyright in this
   image. The full texts of the GPL, LGPL, Apache and other common licences are in
   /usr/share/common-licenses/. Python packages keep their licence files in the
   *.dist-info directories under /app/.venv/lib/python3.12/site-packages/ (the rawpy wheel
   ships LibRaw's licence text next to the library, in rawpy.libs/ or the dist-info directory).

2. Which versions are in this image
   /usr/share/openphotos-native-components.txt lists the installed versions of the media
   packages and the "ffmpeg -version" configuration line (the configure flags). The complete
   package list is `dpkg-query -W`.

3. How to get the corresponding source (GPL-3.0 section 6, LGPL-3.0 section 4)
   The complete corresponding source code of every Debian package in this image, for the
   exact versions installed, is published by the Debian project:

     * On a Debian 13 system with a deb-src line:   apt-get source <source-package>=<version>
     * By version, permanently:   https://snapshot.debian.org/   (search for the source package)
     * Browse:   https://sources.debian.org/   and   https://tracker.debian.org/pkg/<source>

   Source packages relevant here: ffmpeg, x264, x265, libheif, libde265, libvips, libaom,
   dav1d, libvpx, opus, lame, zimg, glib2.0.

   The source of LibRaw is https://www.libraw.org/ (the version rawpy reports, see
   `python -c "import rawpy; print(rawpy.libraw_version)"`), and of the rawpy wheel the sdist
   on https://pypi.org/project/rawpy/ and https://github.com/letmaik/rawpy at the version in
   server/uv.lock.

   The source of OpenPhotos itself is https://github.com/sagnik11/openphotos (AGPL-3.0).

4. Written offer
   If you received this image from the OpenPhotos project and cannot get the source in the way
   described in section 3, the OpenPhotos project will, for at least three (3) years after it
   last distributes this image version, send you the complete corresponding source code of the
   GPL- and LGPL-licensed components in it on a physical medium or by download, for a charge no
   more than the cost of performing the distribution. Open an issue at
   https://github.com/sagnik11/openphotos/issues and name the image tag and digest.

5. Replacing the libraries (LGPL)
   The LGPL libraries are used as shared libraries (system packages, and the LibRaw shared
   object in rawpy.libs/), so you can replace them with your own build: derive your own image
   from this one, or build the server image yourself from server/Dockerfile.

6. Patents
   This offer is a copyright-licence matter only. It grants no patent licence for H.264, HEVC,
   AAC or any other codec; see "Licences of bundled codecs" in docs/self-hosting.md.
```

## Not listed

Development-only tools in `devDependencies` (for example Vite, TypeScript, oxlint and the `@types/*` packages) are used to build and check the project. They are not distributed with OpenPhotos and are not listed here.

When a package is added to `dependencies`, add a row above. `scripts/check-notices.mjs` runs in CI and fails if a runtime dependency is missing from this file.
