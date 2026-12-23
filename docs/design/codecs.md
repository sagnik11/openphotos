# Image codecs and decoders: choices and licences

Status: written with OP-026 (thumbnails and previews) and closed out by OP-032 (codec and decoder
licence review, section 9). Nothing here is legal advice. Sections 1 to 8 are the decisions and
analysis as written with each feature; where the OP-032 inventory of the real image (section 9)
found them wrong, they are corrected in place and the correction is marked "(OP-032)".

## 1. Decision

Images are decoded with **libvips through `pyvips`**, inside a sandboxed child process
(`server/src/openphotos/media/sandbox.py`). libvips is a shared library installed in the image
from Debian packages and linked dynamically.

| Option | Verdict |
|---|---|
| `pyvips` + system libvips + libheif plugins (chosen) | LGPL libraries, dynamically linked, replaceable by the operator. Shrink-on-load keeps a 100 MP JPEG decode in tens of MB. HEIC needs libde265, which Debian ships as a separate plugin package we choose to install. The x265 plugin is simply not installed. |
| `pyvips[binary]` wheel (`pyvips-binary`) | Works with no system packages, which is why it is the Windows development dependency. Built by the libvips project like sharp's prebuilt libvips: AVIF decodes and encodes, but there is **no HEVC encoder** and HEIC decoding is not something we could verify (no way to make a HEIC fixture with it). Not used on Linux or in the image. |
| Pillow + `pillow-heif` | Pillow (HPND) and pillow-heif (BSD-3) are permissive, but the pillow-heif wheels bundle libheif, libde265 **and the x265 encoder (GPL-2.0)**, and Pillow loads whole images in memory with no shrink-on-load for HEIC/AVIF. The GPL encoder cannot be left out of the wheel, so we avoid it. |

The server process never imports `pyvips` and never parses image bytes: only the child does.

## 2. Components in the image

All are dynamically linked system libraries. `/usr/share/openphotos-native-components.txt` in the
image lists the exact Debian package versions that were installed.

| Component | Licence | Role | Notes |
|---|---|---|---|
| libvips | LGPL-2.1-or-later | decode, resize, WebP encode | Debian's build may also link other GPL-compatible libraries (for example libimagequant, GPL-3.0-or-later, used for PNG palette output). All are compatible with AGPL-3.0 (GPL-3.0 section 13 and LGPL-2.1 section 3 allow it). The installed dependency list is in section 9.4: it also includes GPL-2+ and GPL-3+ libraries. |
| libheif | LGPL-3.0-or-later | HEIF/HEIC/AVIF container | Decode only. Codecs are plugins in Debian 13 (`libheif-plugin-*`). |
| libde265 | LGPL-3.0-or-later | HEVC decoder (HEIC) | Patent note below. |
| dav1d | BSD-2-Clause | AV1 decoder (AVIF) | First choice for AVIF. |
| libaom | BSD-2-Clause plus the AOMedia patent licence 1.0 | AV1 decoder (fallback) | Installed as `libheif-plugin-aomdec` (decoder only). |
| libjpeg-turbo | IJG and BSD-3-Clause | JPEG | |
| libwebp | BSD-3-Clause | WebP decode and encode | Derivatives are WebP. |
| libpng, libtiff, GIF reader | libpng-2.0, libtiff, MIT | PNG, TIFF, GIF | |
| lcms2, glib, libexif, orc | MIT, LGPL-2.1+, LGPL-2.1+, BSD-2-Clause | colour management and support | |

**Not installed on purpose:** the `x265` HEVC encoder *plugin for libheif* (GPL-2.0-or-later) and
every other libheif encoder plugin (`libheif-plugin-x265`, `-aomenc`, `-rav1e`, `-svtenc`), and the
`imagemagick` command-line package. (OP-032: the libx265 *library* is nevertheless in the image,
because Debian's `ffmpeg` hard-depends on it, section 9.3; and `libvips42t64` hard-depends on
ImageMagick's `libmagickcore`, poppler and others, section 9.4.) OpenPhotos decodes HEIC
and AVIF; it never encodes them. CI additionally installs `libheif-plugin-x265` and
`libheif-plugin-aomenc` on the test runner only, to generate HEIC and AVIF fixtures; they are not in
the image.

**AVIF thumbnails: decided against (thumbnail delivery, `server/README.md` "Thumbnail sizes").**
The image installs AV1 *decoders* only (`libheif-plugin-dav1d`, `-aomdec`), so libvips cannot
encode AVIF there. The encoder is available without GPL code (`libheif-plugin-aomenc`, libaom,
BSD-2-Clause plus the AOM patent licence; `-svtenc` likewise), so licensing is not what stops it.
Measured size is: at equal PSNR to the WebP thumbnails (generated photo-like pictures, 3:2, 2:3,
1:1 and 3:1, libaom effort 4 against libwebp effort 6) AVIF saved 1 % on average at short edge 200
and 7.5 % at 400 (3 to 10 %), against the 20 % that would justify a second format, and it took 5
to 10 times longer to encode (400 to 1300 ms per thumbnail against 40 to 520 ms). A second format
would also double the thumbnail objects to store, cache and migrate. Revisit if a client
needs less than the WebP files give (it would add an `Accept`-negotiated variant, not replace
these).

Debian's `libvips42t64` can pull in loaders for formats OpenPhotos never accepts (PDF through
poppler, SVG through librsvg, OpenSlide, ImageMagick and others). They are never reached from
user data: the decoder sniffs the magic bytes first and refuses anything but JPEG, PNG, WebP,
GIF, TIFF, HEIC/HEIF and AVIF, and the child runs with `VIPS_BLOCK_UNTRUSTED=1`, which makes
libvips refuse loaders it marks as untrusted. A smaller libvips build for the production image is
a possible hardening; OP-021 kept Debian's package (a source build of libvips and libheif would
have to be maintained and patched by this project) and lists it as a follow-up in
[security.md](./security.md#6-known-gaps).

## 3. AGPL compatibility

OpenPhotos is AGPL-3.0-only. Linking a differently licensed library dynamically is fine when its
licence is compatible with the AGPL: LGPL-2.1-or-later and LGPL-3.0 libraries (libvips, libheif,
libde265) and the BSD, MIT, zlib and IJG libraries all are. An operator can replace the shared
libraries, which is what the LGPL requires. The source of every Debian package is available with
`apt-get source <package>` for the release the image is built on (the base image is Debian 13
`python:3.12-slim`); the licence texts are in `/usr/share/doc/<package>/copyright` and stay in
the image. The `pyvips` Python package is MIT. The Windows-only `pyvips-binary` wheel bundles
LGPL-3.0-or-later libvips and is a development tool, never distributed by this project.

## 4. HEVC and AV1 patents

* **HEIC is HEVC (H.265).** HEVC is covered by patents held by several pools (Access Advance,
  Via LA and others) and by some companies outside the pools. Whether a software decoder
  distributed by an open source project needs a licence depends on the jurisdiction, and the pools
  have not offered terms for free software. libde265 is a clean, LGPL implementation; its authors
  do not claim a patent licence for it.
* OpenPhotos does not distribute a patent licence for HEVC. The image contains a decoder only;
  whether that needs a licence is for the operator's counsel to decide (section 9.7).
  Operators in jurisdictions or organisations where that is a concern can build the image without
  `libheif-plugin-libde265`: HEIC then fails with `preview_status = failed` and `preview_error =
  unsupported`, and everything else keeps working (originals are stored untouched either way).
* **AVIF is AV1.** AOMedia's patent licence is royalty free and covers decoders (libaom, dav1d).
  Some claims by non-members are public (Sisvel's AV1 pool); see section 9.7.
* No H.264, HEVC or AAC *encoding* is part of OP-026; the video proxy (OP-028, section 6) has its own
  switch (`OPENPHOTOS_VIDEO_PROXY=off`).

## 5. What the sandbox does and does not give

| Control | Linux | Windows (development) |
|---|---|---|
| Separate process, killed at a wall-clock deadline | yes | yes |
| Address-space limit (`RLIMIT_AS`), CPU limit, no core dumps, 64 open files | yes | no (no-op) |
| Environment rebuilt from scratch (no secrets, no proxy variables) | yes | yes |
| Original passed through a pipe from memory, no temp file | yes | yes |
| Network namespace (`unshare(CLONE_NEWNET)`) | when the kernel and container profile allow it (Docker's default seccomp profile blocks `unshare`) | no |
| Audit hook refusing sockets, new processes, `exec` and `fork` in the child's Python | yes | yes |
| Magic-byte allow-list and `VIPS_BLOCK_UNTRUSTED` | yes | yes |
| Maximum pixels, maximum original size | yes | yes |

The audit hook stops Python code in the child, not native code. A memory-corruption bug in
a decoder that reaches arbitrary code execution can still open sockets when the namespace step
was not possible. Run the worker with a network policy that allows only the database and the
bucket (R5 in the risk register), a read-only root filesystem, a non-root user, and the default
or a stricter seccomp profile; a stricter seccomp filter for the child (allowing only read,
write, mmap and futex) is the next hardening step.

## 6. Video: ffmpeg and ffprobe (OP-028)

Written with OP-028; same status as the rest of this file (input for OP-032, not legal advice).

### 6.1 What is installed and how it is used

The image installs Debian 13's `ffmpeg` package (pinned to the 7.1 series, `ffmpeg=7:7.1.*`), which
brings `ffprobe`, the `libav*` libraries and the codec libraries Debian links into it. Debian
builds ffmpeg with `--enable-gpl` (and, as the OP-032 inventory showed, **without**
`--enable-version3` and without `--enable-nonfree`) and, among others, **libx264** (H.264 encoder,
GPL-2.0-or-later), **libx265** (HEVC encoder, GPL-2.0-or-later; linked, never used by OpenPhotos),
libzimg (HDR tone mapping, WTFPL-2.0), libvpx, libaom, dav1d, libopus and libmp3lame. The binary as
a whole is therefore **GPL-2.0-or-later** (section 9.3 has the full configuration); the ffmpeg source
files themselves are LGPL-2.1-or-later and GPL-2.0-or-later. The image records the Debian package
versions and the `ffmpeg version` and `configuration:` lines of `ffmpeg -version` in
`/usr/share/openphotos-native-components.txt`, and the build fails if the encoder list has no
libx264 or the build is `--enable-nonfree`. (OP-032: the first version of this section said
"version 3" and recorded the wrong lines.)

OpenPhotos uses ffmpeg only as a **separate executable**: `ffprobe` and `ffmpeg` are started with an
argument list, read files in a scratch directory, write files and standard output, and exit; nothing
is linked into the Python process and there is no shared address space (`openphotos.media.ffmpeg`).
What it is used for: `ffprobe` (facts), one frame as PNG (poster), and an H.264/AAC proxy. HEVC and
other source codecs are only *decoded* (by ffmpeg's own LGPL decoders); nothing is encoded but
H.264 (libx264) and AAC (ffmpeg's native encoder).

### 6.2 Licence analysis

* **Our code and ffmpeg are separate works.** The GPL FAQ treats pipes, command-line arguments and
  files between two programs as ordinary communication between separate programs unless they
  exchange complex internal data structures. We pass file names, flags, JSON and image bytes. The
  AGPL-3.0 licence of OpenPhotos therefore does not extend to ffmpeg, and ffmpeg's GPL does not
  extend to OpenPhotos. Each keeps its own terms; the Docker image is an *aggregate* of the two.
* **Even if it were called a combined work, it would be allowed.** GPL-3.0 section 13 and AGPL-3.0
  section 13 let a GPL-3.0 work and an AGPL-3.0 work be combined: the GPL terms stay on the GPL
  part, the AGPL terms (including the network clause) on the AGPL part. The trap would be
  GPL-2.0-*only* code, which cannot be combined with AGPL-3.0. Debian's ffmpeg is configured with
  `--enable-gpl` only, so it is GPL-2.0-*or-later* (a recipient may take it under version 3), and
  x264 and x265 are "or later" too. We link nothing, so the question does not arise for the Python
  code.
* **AGPL section 13 and the network.** Section 13 obliges an operator who *modifies* OpenPhotos to
  offer the source to remote users. It is not triggered by an unmodified ffmpeg on the server, and
  the GPL has no network clause: running ffmpeg to answer requests, without handing the binary to
  anyone, creates no GPL duty. Duties start when the image is **distributed** (pushed to a registry,
  attached to a release, given to someone).
* **Distributing the image** conveys ffmpeg, x264 and x265 as object code: GPL-3.0 section 6
  requires the corresponding source with it or a written offer. For unmodified Debian packages the
  practical route is the one base-image maintainers use: keep each package's
  `/usr/share/doc/<package>/copyright` in the image (it is: nothing is deleted), record the exact
  versions (`openphotos-native-components.txt`), and state in the release notes that the source is
  `apt-get source ffmpeg x264 x265 ...` for those versions from Debian 13, kept available at
  `snapshot.debian.org` and `deb-src`. OP-032 settled the wording: it is `server/docker/SOURCE-OFFER.txt`, copied into the image as
  `/usr/share/doc/openphotos/SOURCE-OFFER.txt` (section 9.5; GPL-3.0 section 6(b) asks for
  three years).
* **Operators who build the image themselves** download the packages from Debian and distribute
  nothing, so no GPL duty arises for them.
* **Operators who want no GPL binary in the image** have three options: (1) point
  `OPENPHOTOS_FFMPEG_PATH` and `OPENPHOTOS_FFPROBE_PATH` at their own build, for instance a static
  or an LGPL-only build, or the host's ffmpeg in a mount; (2) build the image variant described
  next; (3) switch proxies off. Probing and poster frames need no GPL component.
* **An LGPL-only ffmpeg** (no `--enable-gpl`, so no libx264, libx265 or libzimg) can still run
  `ffprobe`, decode every source codec, scale, pick a poster frame and write PNG. It cannot encode
  H.264 with libx264 (the encoders that remain are hardware ones, VAAPI, VideoToolbox and NVENC,
  whose licences are the platform's, and OpenH264, whose Cisco-built binary carries Cisco's patent
  licence but is not in Debian main), and it has no `zscale` filter, so HDR posters are not tone
  mapped (the job then falls back to the plain conversion). With such a build set
  `OPENPHOTOS_VIDEO_PROXY=off`: videos that are not already browser playable are then served as the
  original. OP-032 decided not to ship it as a second image variant now (section 9.6); the code needs no
  change for it.

### 6.3 Patents

* **H.264 (AVC).** Encoding with libx264 happens on the operator's own server for the operator's
  own files; this project sells, broadcasts and distributes no H.264 stream. Via LA (the AVC pool)
  licenses makers of encoders and decoders and distributors of such products; the x264 project
  distributes source only and leaves licences to those who ship binaries. Publishing an image that
  contains a compiled encoder is a distribution of an AVC encoder: whether that needs a licence
  depends on the jurisdiction and on the patents still in force (the oldest AVC patents have
  expired; some run to about 2030). We make no claim either way (section 9.7).
  `OPENPHOTOS_VIDEO_PROXY=off` removes all H.264 *encoding* from a running instance.
* **AAC.** AAC-LC is encoded with ffmpeg's native encoder. The core AAC-LC patents (Via LA's AAC
  pool) are largely expired; HE-AAC and later profiles are not encoded. Not verified; section 9.7.
* **HEVC.** Decoding only, through ffmpeg's built-in decoder, for iPhone and other HEVC originals.
  Same position as HEIC in section 4: no patent licence is distributed, none is claimed. The HEVC
  *encoder* (libx265) is linked into Debian's ffmpeg but never invoked: the argument lists in
  `media/ffmpeg.py` name `libx264`, and the poster is written as PNG.
* **Browsers.** H.264/AAC in MP4 is the one combination every target browser (Safari included)
  plays without extra codecs, which is why it is the proxy format and why originals already in it
  are served as they are.

### 6.4 What the sandbox does for ffmpeg

Described in `server/README.md` ("Video") and in the docstrings of `media/ffmpeg.py`,
`media/_tool_child.py` and `jobs/scratch.py`. In short: an argument list without a shell, a clean
environment, no stdin, a wall-clock deadline that kills the process group, `RLIMIT_AS`,
`RLIMIT_CPU`, `RLIMIT_FSIZE`, `no_new_privs` and a network namespace where the kernel allows it
(where a container profile forbids the namespace, `-protocol_whitelist file,pipe` is what keeps
ffmpeg off the network), and only six demuxers (MP4/MOV/3GP, Matroska/WebM, AVI, MPEG-TS, and
MPEG-PS and MXF for files with those names) are ever selected, by magic bytes and `-f`, which keeps playlists, `concat` scripts and other text
formats away from ffmpeg altogether.

## 7. RAW: LibRaw through rawpy (OP-027)

Written with OP-027; same status as the rest of this file (input for OP-032, not legal advice).

### 7.1 Decision

RAW files are handled in two steps, both in the sandboxed decoder child (section 5):

1. the **embedded JPEG** the camera rendered, found by our own bounded parser
   (`openphotos.media.rawscan`: TIFF IFDs, the RAF header, CR3 boxes) and decoded by libvips like
   any JPEG;
2. when there is none of at least 1600 px, **LibRaw develops the sensor data**, through the
   `rawpy` Python wrapper (camera white balance, AHD, sRGB, 8 bit, half size over 4096 px).

| Option | Verdict |
|---|---|
| `rawpy` (MIT wrapper; the wheel bundles LibRaw as a shared library) in the child (chosen) | One `pip`/`uv` wheel per platform (manylinux, Windows, macOS), so development, CI and the image run the same decoder and the tests need no system package. In-process calls with a memory buffer or a path: no temp files, no extra process, and the child's audit hook, rlimits and deadline already apply. LibRaw knows more cameras than any alternative here and tracks new models. The wheel's LibRaw is built **without the GPL2 and GPL3 demosaic packs** (`rawpy.flags` reports `DEMOSAIC_PACK_GPL2: False`, `DEMOSAIC_PACK_GPL3: False`) and without RawSpeed. |
| libvips's own RAW loader | None exists: libvips has no LibRaw loader (its `rawload` reads headerless pixel data). RAW files reach libvips only through ImageMagick's delegates; the image has ImageMagick's library as a dependency of libvips (OP-032, section 9.4) but the child sets `VIPS_BLOCK_UNTRUSTED` and the magic-byte allow-list never lets a RAW file reach it. Rejected. |
| `dcraw_emu` / `dcraw` as a subprocess through `_tool_child.py` | Needs the `libraw-bin` Debian package (a second copy of LibRaw to patch), writes PPM/TIFF through files or a pipe, and each call is one more process to sandbox. It would be the fallback if the wheel stopped being maintained; Debian's `libraw23t64` is the same LibRaw, so the licence position is the same. Not used. |
| `libraw` Debian package plus our own binding | We would own a C binding for a decoder that `rawpy` already wraps. Rejected. |
| ExifTool for the embedded preview (`-b -PreviewImage`) | Perl, a second large parser on hostile input and a licence (Artistic/GPL) to carry; `rawscan` is a few hundred lines of bounded Python and needs no process. Rejected. |

The server process never imports `rawpy` and never decodes RAW pixels. It does run `rawscan`
(pure Python, memory safe, bounded: IFD, entry, box and segment counts, and bytes read) on ranged
reads of the original to find the preview, because decrypting a 100 to 400 MB file to look at its
header is what the "Heavy files" rules in `server/README.md` avoid. The only thing that leaves that
parser is a byte range of a JPEG, and a JPEG goes to the sandbox.

### 7.2 Licences

| Component | Licence | Notes |
|---|---|---|
| `rawpy` 0.26 | MIT | Cython wrapper. |
| LibRaw 0.22 (inside the wheel: `raw_r.dll` on Windows, `libraw_r-*.so` in `rawpy.libs/` on Linux) | LGPL-2.1 **or** CDDL-1.0 (dual) | We rely on the LGPL-2.1 option. The wheel ships the LGPL text as `LICENSE.LibRaw`. |
| numpy | BSD-3-Clause | Dependency of `rawpy` for pixel arrays. Its wheel bundles OpenBLAS (BSD-3-Clause) and, on some platforms, libgfortran and libgcc (GPL-3.0 with the GCC Runtime Library Exception). |
| OpenMP runtime (`libgomp`, `vcomp140.dll`) | GPL-3.0 with the GCC Runtime Library Exception; Microsoft redistributable | Bundled in the wheels for LibRaw's `OPENMP` flag. |

* **LGPL-2.1 and an AGPL-3.0 server.** `rawpy` (MIT) loads LibRaw as a shared library; our code
  calls only `rawpy`. LibRaw is therefore a separate library used dynamically, not part of our
  source. LGPL-2.1 section 6 requires that a user can replace the library with a modified version:
  the shared object sits in `site-packages/rawpy.libs/` and can be swapped, or the operator can
  `pip install --no-binary rawpy rawpy` against a LibRaw of their own. Section 6 also asks us not to
  forbid reverse engineering for debugging such modifications, which AGPL does not.
  Conveying the image conveys LibRaw as object code: the licence text and the source offer follow
  the same route as the Debian packages (section 3: `LICENSE.LibRaw` stays in the image; the
  corresponding source is LibRaw 0.22 from https://www.libraw.org/ and the rawpy sdist on PyPI; the
  exact versions are in `uv.lock`). OP-032 settled the wording (section 9.5).
* **CDDL-1.0 option.** If LGPL-2.1 were ever a problem (it is not an AGPL-compatibility issue,
  since AGPL-3.0 works may link LGPL libraries dynamically), LibRaw can be taken under CDDL-1.0:
  file-level copyleft, no restriction on the larger work. Either way the answer is the same for
  us, which is why the choice is documented here rather than made in code.
* **No GPL code is added.** The demosaic packs (GPL-2.0 and GPL-3.0) are off in the wheel; if an
  operator builds `rawpy` against a LibRaw with them enabled, the combined binary is theirs.
* **Camera patents and maker colour data.** LibRaw decodes the file formats; it embeds no
  camera maker's patents or ICC profiles of ours. DNG is an open specification (Adobe grants a
  royalty-free patent licence for it). We have not verified that nothing in the Canon CR3 (C-RAW)
  path needs a licence: LibRaw implements it from reverse engineering.

### 7.3 What the sandbox does for LibRaw

LibRaw is C++ that parses hostile input (it has had memory-safety CVEs in format parsers), so it
runs only in the child of section 5: `RLIMIT_AS`, CPU limit, deadline, no network (namespace or
audit hook), clean environment, magic-byte allow-list (TIFF family, RAF, CR3, CRW, MRW, X3F; a
JPEG or PNG named `.cr2` goes to the ordinary image path instead) and the declared-pixel check
(`sizes.raw_width * raw_height` against `OPENPHOTOS_DECODE_MAX_PIXELS`) before `postprocess`. The
child imports `rawpy` before the audit hook is installed, because loading the extension needs
`ctypes.dlopen`-like calls that the hook then forbids. Half-size development keeps a 100 MP file
near 1.5 GB of address space (the 4 GiB default holds up to the pixel-shift sizes: those are
developed at half size too).

## 8. Open items for OP-032

Closed by section 9. What stays open (owner decisions and legal questions) is in section 9.8.

## 9. Licence review of the published images (OP-032)

Written 2026-12-21. **This is an engineering inventory and a reading of licence texts, not legal
advice.** Nobody has searched patent registers for this project, and no lawyer has reviewed it.

### 9.1 How the inventory was made

The `Image inventory` workflow (`.github/workflows/image-inventory.yml`,
`scripts/image-inventory.sh`, `scripts/image_inventory.py`) builds the server, auth and web images
and uploads what is really inside them as the artifacts `image-inventory-server`, `-auth` and
`-web` (kept 90 days): `dpkg-packages.tsv` and `dpkg-licences.txt` (every Debian package with
version, source package and the `License:` fields of its `copyright` file), the `ffmpeg -version`,
`-buildconf`, `-encoders` and `-decoders` output, `ldd` of ffmpeg and libvips, the libheif plugin
directory, `python-licences.md` (every Python distribution with its licence metadata, the native
libraries wheels bundle, the `rawpy` and LibRaw flags), `npm-licences.tsv` and `apk-installed.txt`.
It also **fails** when ffmpeg is a `--enable-nonfree` build, when a libheif encoder plugin or the
`imagemagick` package is installed, when LibRaw has a GPL demosaic pack, or when the written offer
is missing from the image. `server/Dockerfile` has the same checks at build time. The numbers below
are from that run on the Debian 13 base pinned in the Dockerfile; re-run the workflow (it also has a
manual trigger) when the base image digest or `uv.lock` changes.

### 9.2 What ships

| Image | Base | Media components |
|---|---|---|
| `server` (api, worker, migrations, CLI) | `python:3.12-slim-trixie` (Debian 13), 356 packages | everything in sections 9.3 to 9.5 |
| `auth` | `node:24-trixie-slim` (Node 24.24, 78 Debian packages), 62 npm packages | none: no codec, decoder or media library |
| `web` (proxy and the built SPA) | `caddy:2.11.9` (Alpine 3.24, 31 apk packages), Caddy 2.11.9 with its Go modules | none |

`auth` and `web` contain no media code. Their npm packages are MIT (57), ISC (2), 0BSD (2),
BSD-3-Clause (1) and Apache-2.0 (1) by their own metadata; the Alpine base has GPL-2.0-only parts
(busybox, apk-tools, alpine-baselayout, scanelf), which are ordinary base-image obligations
(section 9.5). The Go modules inside the Caddy binary are listed by `caddy build-info` in the
`image-inventory-web` artifact.

### 9.3 Server image: codec, decoder and media libraries

Versions are the ones in the inventory run; `/usr/share/openphotos-native-components.txt` in each
built image has its own.

| Component | Version in the image | Licence (Debian `copyright` / wheel metadata) | How it is used | Obligations and notes |
|---|---|---|---|---|
| ffmpeg, ffprobe (`ffmpeg`, `libavcodec61`, `libavformat61`, `libavfilter10`, `libavutil59`, `libswscale8`, `libswresample5`, ...) | 7:7.1.6-0+deb13u1 | **GPL-2.0-or-later as built** (`--enable-gpl`; no `--enable-version3`, no `--enable-nonfree`). The source files are LGPL-2.1-or-later and GPL-2.0-or-later (the package's copyright file also lists some GPL-3+ files) | separate executable, one process per call, shared libraries only inside that process | GPL source offer on distribution (9.5). Notice and licence text stay in `/usr/share/doc/ffmpeg/copyright`. Patents: 9.7 |
| libx264 | 2:0.164.3108+git31e19f9-2 | GPL-2.0-or-later | H.264 encoder, loaded by ffmpeg, **used** for the proxy (`-c:v libx264`) | as ffmpeg. AVC patents |
| libx265 | 4.1-2 | GPL-2.0-or-later | HEVC encoder, loaded by ffmpeg (`libavcodec61` Depends on it), **never invoked** | cannot be removed without replacing Debian's ffmpeg (9.6). HEVC patents |
| libvpx9, libaom3, libdav1d7, libopus0, libmp3lame0, libzimg2, others that ffmpeg links (over 200 shared libraries in all, among them libass, libvidstab, librubberband, libsvtav1, librav1e, libjxl, libbluray, libdvdnav, ...) | libvpx 1.15.0, libaom 3.12.1, dav1d 1.5.1, opus 1.5.2, lame 3.100, zimg 3.0.5 | BSD-3-Clause, BSD-2-Clause plus the AOM patent licence, BSD-2-Clause, BSD-3-Clause, LGPL-2.1-or-later, WTFPL-2.0; the rest GPL-2+ (vidstab, rubberband, dvdnav, libcaca and others), LGPL-2.1+ or permissive | decoded or ignored by ffmpeg; the proxy uses only libx264 and ffmpeg's native `aac` | GPL/LGPL source and copyright files come from Debian. Nothing here is called by OpenPhotos except decoding of source files |
| libheif1 + plugins `libheif-plugin-libde265`, `-dav1d`, `-aomdec` | 1.23.7-2~deb13u1 | LGPL-3.0-or-later (the package's `copyright` also lists BSD, MIT and GPL-3+ files for build and example code, not for the library) | loaded by libvips (`heifload`), decode only | LGPL: replaceable shared library (9.5) |
| libde265-0 | 1.1.3-0+deb13u1 | LGPL-3.0-or-later (some files LGPL-2.1+) | HEVC decoder for HEIC, dynamic plugin | LGPL. HEVC patents |
| libvips42t64 | 8.16.1-1+deb13u2 | LGPL-2.1-or-later | decode, resize, WebP encode, in the decoder child, through `pyvips` (cffi, MIT) | LGPL: replaceable shared library |
| libvips's other hard dependencies (see 9.4) | Debian 13 | mixed, including GPL-2+ (fftw3), GPL-3+ (libimagequant, liblqr), GPL-2/3 (poppler), ImageMagick licence | loaded when libvips loads | 9.4 |
| `rawpy` | 0.26.1 | MIT | Python wrapper, in the decoder child | MIT notice |
| LibRaw (`rawpy.libs/libraw_r-*.so.24.0.0`) | 0.22.0 (as `rawpy.libraw_version` reports) | LGPL-2.1-only terms chosen from LGPL-2.1 / CDDL-1.0 | shared object bundled in the wheel | 9.5. Built **without** the GPL2 and GPL3 demosaic packs and RawSpeed (the workflow asserts it) |
| libraries bundled in `rawpy.libs/` | as in the wheel | libjasper (JasPer 2.0, MIT-like), libjpeg (libjpeg-turbo, IJG and BSD-3-Clause), liblcms2 (MIT), libgomp (GPL-3.0 with the GCC Runtime Library Exception) | LibRaw's own dependencies | notices only; the runtime exception means libgomp imposes no copyleft on programs that use it |
| `numpy` and `libscipy_openblas64_` | 2.5.5 | BSD-3-Clause, plus bundled permissive licences (0BSD, MIT, Zlib, CC0-1.0, OpenBLAS BSD-3-Clause) | arrays for rawpy | notices |
| `psycopg` and `psycopg-binary` | 3.3.10 | LGPL-3.0-only; the wheel bundles libpq (PostgreSQL licence), OpenSSL 3 (Apache-2.0), Cyrus SASL, MIT Kerberos, OpenLDAP, libxcrypt (LGPL-2.1+), keyutils, libcom_err | database driver, in the server process | LGPL-3.0: replaceable (`pip install --no-binary psycopg`), see 9.5. Not a codec, listed because it is the other LGPL component of the Python environment |
| `cryptography` | 51.0.1 | Apache-2.0 OR BSD-3-Clause; the wheel statically links OpenSSL (Apache-2.0) | encryption at rest | notices |
| libpq5 and `postgresql-client-16`, `-17`, `-18` | 19.0-2.pgdg13+1 / 16.16, 17.12, 18.7 | PostgreSQL licence | `pg_dump`, `pg_restore` separate executables | notices |
| All other Python distributions (about 45: fastapi, starlette, pydantic, sqlalchemy, aiobotocore, aiohttp, uvloop, ...) | `uv.lock` | MIT, BSD, Apache-2.0, PSF-2.0, 0BSD, MIT-0 per `python-licences.md` (python-dateutil reports "Dual License": Apache-2.0 and BSD-3-Clause) | server code paths | notices |
| Debian base system | 356 packages | mixed, including GPL-3+ (bash, coreutils, grep), LGPL, MPL-2.0 (ca-certificates) | OS | Debian base-image obligations (9.5) |

Not in the image: **ExifTool** (the plan names it for metadata writing, nothing runs it yet; when
it ships it is a Perl program under the Artistic licence or GPL-1.0-or-later, used as a separate
executable), **Pillow** and **pillow-heif**, the `imagemagick` package and its binaries,
`libheif-plugin-x265`, `-aomenc`, `-rav1e`, `-svtenc`, `-kvazaar`, the libraw command-line tools,
`libraw1394` (a FireWire library unrelated to LibRaw).

### 9.4 Corrections to earlier sections (found by the inventory)

* **libvips pulls in much more than expected.** `libvips42t64` hard-depends on ImageMagick's
  `libmagickcore-7.q16-10`, poppler (`libpoppler147`, GPL-2 or GPL-3), `librsvg2-2`,
  `libopenslide0`, `libcfitsio`, `libmatio`, `libhdf5`, `libopenexr`, `libjxl`, `libfftw3`
  (GPL-2+), `libimagequant0` (GPL-3.0+), `liblqr-1-0` (GPL-3) and Debian's own **`libraw23t64`**
  0.21.4 (LGPL-2.1 or CDDL-1.0, a second LibRaw, used by ImageMagick, never by OpenPhotos). The
  earlier text that the image installs "no ImageMagick" and "no GPL code besides ffmpeg" was wrong
  for the libraries. The security posture is unchanged (magic-byte allow-list,
  `VIPS_BLOCK_UNTRUSTED`, sandboxed child, `docs/design/security.md` section 6), but the attack
  surface is larger than the list in section 2.
* **Licence consequence of the GPL libraries libvips loads.** The decoder child is a Python process
  that loads libvips (LGPL) which in turn loads GPL-2+ and GPL-3+ libraries. A process that loads
  GPL libraries is, on the FSF's reading, a combined work of those libraries and everything linked
  into it. Our code in that process is `pyvips`' binding (MIT) and the child's Python. All the GPL
  libraries involved are "GPL-2.0-or-later", "GPL-3.0-or-later" or "GPL-2 or GPL-3": none is
  GPL-2.0-only, so the combination can be taken under GPL-3.0, which GPL-3.0 section 13 and AGPL-3.0
  section 13 allow to be combined with AGPL-3.0 code. The conclusion is that it is licence-compatible
  and our AGPL code stays AGPL. It is the same reasoning as for ffmpeg, except that here the
  program is in-process. This relies on each package's own copyright file (read from Debian's
  `License:` fields, not from the full source), see 9.8.
* **ffmpeg is GPL-2.0-or-later, not GPL-3.0-or-later.** Debian configures `--enable-gpl` without
  `--enable-version3`. Sections 6.1 and 6.2 were corrected.
* **The configuration line was not recorded.** The Dockerfile kept the wrong two lines of
  `ffmpeg -version` (version and compiler; the `configuration:` line is the third). Fixed, and the
  workflow stores the whole `-version` and `-buildconf` output.
* **x265 cannot be removed.** The plan was to drop it from the image if unused. The libheif x265
  plugin (the HEIC encoder) was already absent and is now asserted absent. The remaining
  libx265 is the library Debian's `libavcodec61` depends on: `apt-get remove libx265-215` would
  remove ffmpeg. Removing it needs a custom ffmpeg build (9.6).

### 9.5 Obligations, and how each is met

* **Notices and licence texts.** Debian packages keep their `/usr/share/doc/<package>/copyright`
  (the slim base keeps these; the Dockerfile fails the build if the ones for ffmpeg, libheif,
  libde265, libvips, libx264 or libx265 are missing) and the full GPL, LGPL, Apache and other
  texts are in `/usr/share/common-licenses/`. Wheels keep their `*.dist-info` licence files. The
  repository's `THIRD_PARTY_NOTICES.md` lists every component above with its licence.
* **GPL source offer (ffmpeg, x264, x265, and any other GPL package) and LGPL source.** Publishing
  the image conveys these as object code. GPL-3.0 section 6 (and 6(b) in particular) is met by a
  written offer valid for at least three years, here **`server/docker/SOURCE-OFFER.txt`, installed in
  the image as `/usr/share/doc/openphotos/SOURCE-OFFER.txt` and reproduced in
  `THIRD_PARTY_NOTICES.md`**. It points to the exact Debian source packages (`apt-get source`,
  `snapshot.debian.org`, `sources.debian.org`), to LibRaw and rawpy at the versions in `uv.lock`, and
  offers to send the source on request. Debian archives old source packages at `snapshot.debian.org`,
  which is why the offer names it. Nothing is modified, so no patches have to be
  published. The offer is only a duty once an image is published; today none is (`docs/design/
  security.md` section 6).
* **LGPL relinking.** The LGPL requirement (LGPL-2.1 section 6, LGPL-3.0 section 4) is that a user
  can replace the library with a modified version and run the program against it, and that the
  notice and licence text are given. Debian's libvips, libheif, libde265 and the libraries libvips
  uses are shared objects: an operator derives an image from ours and installs different packages,
  or builds the image with other packages. LibRaw is a shared object in `rawpy.libs/` inside the
  wheel. A Python wheel is not "linked" in the C sense: `rawpy`'s extension module (MIT) is linked
  against `libraw_r-<hash>.so.24.0.0`, which `auditwheel` placed in `rawpy.libs/` with a patched
  name (the hash) and an RPATH. Relinking means (a) replacing that file in
  `/app/.venv/lib/python3.12/site-packages/rawpy.libs/` with a modified build of the same ABI
  (soname `libraw_r.so.24`) under the hashed file name, or (b) the cleaner route:
  `pip install --no-binary rawpy rawpy` (or `uv sync --no-binary-package rawpy`) with your own
  LibRaw in the build environment (rawpy's `RAWPY_USE_SYSTEM_LIBRAW=1`; check its README for the
  current switch), which builds `rawpy` against your
  library. The corresponding LibRaw source and the `rawpy` sdist are public (`SOURCE-OFFER.txt`).
  `psycopg-binary` is the same: use `psycopg[c]` or `psycopg` without `-binary` to link your own
  libpq. Neither module is modified by us, and the AGPL licence does not restrict reverse
  engineering for debugging such changes.
* **LibRaw's two licences.** LibRaw is available under LGPL-2.1 or CDDL-1.0 at the recipient's
  choice. We rely on LGPL-2.1 (permitted for use inside an AGPL-3.0 server because the library is a
  separate shared object, see section 7.2). CDDL-1.0 is file-level copyleft and would also work. The
  wheel ships the licence text it was built under; `THIRD_PARTY_NOTICES.md` names both.
* **Base-image obligations** (bash, coreutils and the rest of Debian or Alpine under GPL or LGPL)
  are met the same way: copyright files in the image, source from Debian
  (`apt-get source`) and Alpine (`aports`), covered by the same written offer.
* **AGPL-3.0 for OpenPhotos itself** is outside this document.

### 9.6 ffmpeg: licence position, and options for a smaller GPL and patent surface

* **Separate executable, so no licence contagion either way.** `media/ffmpeg.py` starts `ffmpeg`
  and `ffprobe` with an argument list and talks to them through files and pipes. That is the case
  the GPL FAQ treats as separate programs ("pipes, sockets and command-line arguments are
  communication mechanisms normally used between two separate programs"), as long as the two do
  not exchange complex internal data structures, and they do not. ffmpeg's GPL does not extend to
  OpenPhotos' AGPL code, and the AGPL does not extend to ffmpeg. The image is an aggregate. Even
  on the opposite view the combination would be allowed, because ffmpeg is GPL-2.0-*or-later*
  (section 6.2). The image conveys the ffmpeg binary, so its GPL terms (source offer, licence text)
  apply to that part.
* **x265 cannot be dropped with Debian's ffmpeg.** Options if the project wants to: (1) ship an
  ffmpeg built from Debian's source with `--disable-libx265` (a `debian/rules` change and our own
  package or a builder stage, with security updates then ours to follow); (2) a static LGPL-only
  ffmpeg that has no libx264 and so no H.264 proxy, section 6.2; (3) operators supply their own
  ffmpeg through `OPENPHOTOS_FFMPEG_PATH` and `OPENPHOTOS_FFPROBE_PATH`. None is done now: the
  gain is removing an HEVC *encoder* that is never run, while the HEVC *decoder* (built into
  ffmpeg, plus libde265) stays, so the patent position for HEVC is unchanged by removing x265.
* **No change to the image's codec set was made in OP-032.** The only removable component, the
  libheif x265 plugin, was never installed.

### 9.7 Patents (information for operators, not legal advice)

Copyright licences (GPL, LGPL, BSD) say nothing about patents. A codec can be free software and
still be covered by patents held by third parties, and the law differs by country: software
patents are not enforceable in much of the world and are enforced in some places, notably the
United States. This section states what is known, in plain language. It does not say any
particular use needs a licence or does not.

| Codec | What OpenPhotos does with it | What is publicly known |
|---|---|---|
| **H.264 / AVC** | encodes the video proxy with libx264 on the server that runs it; decodes H.264 sources with ffmpeg | A patent pool run by Via LA (formerly MPEG LA) licenses AVC encoders, decoders and some distribution. The x264 project provides source code only and leaves any patent licence to whoever distributes binaries. Many AVC patents have expired; some are reported to run to about 2030. We have not checked individual patents. |
| **HEVC / H.265 (and HEIC, which is HEVC in a HEIF container)** | decodes HEIC (libde265) and HEVC video (ffmpeg's decoder); never encodes (libx265 is linked into ffmpeg but not called) | Several groups license HEVC (Access Advance, Via LA, and some holders outside the pools). The pools have not offered terms for free software. Terms for software decoders shipped by a project, as opposed to a device maker, are unclear. libde265's authors do not claim a patent licence. |
| **AAC** | encodes AAC-LC audio in the proxy with ffmpeg's native encoder; decodes AAC | Via LA runs an AAC pool. Patents for AAC-LC are reported to have largely expired. HE-AAC is not produced. We have not checked. |
| **AV1 (AVIF)** | decodes only (dav1d, libaom) | AOMedia members grant a royalty-free patent licence for conforming implementations; some non-members have asserted claims (for example Sisvel's AV1 pool). |
| **VP9, Opus, WebP, VP8, JPEG, PNG, TIFF** | decode; WebP encode (thumbnails) | Google grants a royalty-free patent licence for VP8, VP9 and WebP; Opus has royalty-free grants from its contributors. |
| **RAW formats (LibRaw), DNG** | decode only | Camera makers' formats are reverse engineered. Adobe grants a royalty-free licence for the DNG specification. We know of no patent claim on the Canon CR3 path, but have not searched. |

What follows for people who publish or run images:

* **Running your own copy for your own photos** is the common case. The images are built or
  pulled and run on your server; no stream is sold or broadcast. Whether the codec patents matter
  to you depends on your country and on whether you or your organisation distribute the software
  to others. Ask your counsel if you are a company or run it for customers.
* **Publishing an image** that contains an AVC encoder (libx264) and HEVC and AAC code is a
  distribution of software by whoever publishes it. This project has not obtained or paid for any
  patent licence and does not claim that none is needed. Whoever publishes images (the project, or
  you if you re-publish) carries that question. This is an open question for the owner (9.8).
* **Things an operator can do, from smallest to largest:**
  1. `OPENPHOTOS_VIDEO_PROXY=off` on the worker: no video is ever transcoded, so the running
     server encodes nothing in H.264 or AAC. Videos that are not already browser-playable are
     served as the original. The poster frame and the facts are still made. Server README "Video"
     has the table of what each setting gives.
  2. Run the image with your own ffmpeg (`OPENPHOTOS_FFMPEG_PATH`, `OPENPHOTOS_FFPROBE_PATH`), for
     instance an LGPL-only static build.
  3. Build the image without `libheif-plugin-libde265` (remove it from the `apt-get install` line
     of `server/Dockerfile`): HEIC then fails as `unsupported` and everything else works, originals
     are stored untouched. Remember that ffmpeg's built-in HEVC decoder is still there for video.
  4. Build the image from your own ffmpeg without libx264, libx265 and the other GPL and
     patent-bearing codecs, and use a royalty-free proxy (below).
* **A royalty-free proxy codec (VP9 or AV1 with Opus, in WebM or MP4) was considered and is *not*
  implemented.** It would not be small: today the plan, the content type, the proxy file name, the
  range-served object, the "already browser-playable" test, the poster pipeline and the tests
  assume H.264/AAC in MP4, and `media/ffmpeg.py` builds one argument list. A `video_proxy_codec`
  setting would have to choose the encoder and flags, the container, the extension and
  content type, and the browser-compatibility test; and Safari's VP9 and AV1 support depends on
  the OS version and, for AV1, on hardware decoding, so a VP9 or AV1 proxy as the default would
  break playback on older iPhones and Macs. The default must stay H.264 for Safari. Also, VP9
  encoding with libvpx is several times slower than libx264 at the same size, and AV1
  (libsvtav1) needs more memory. Design for a follow-up: `OPENPHOTOS_VIDEO_PROXY_CODEC=h264|vp9`
  (default `h264`), `vp9` giving WebM with `libvpx-vp9` and `libopus`, rejected at startup if the
  ffmpeg lacks the encoder, and recorded in each proxy row so that a change re-proxies only on
  request. Until then, `OPENPHOTOS_VIDEO_PROXY=off` is the switch, and the CI image build asserts
  that libvpx-vp9 and libopus are present in the ffmpeg so the follow-up needs no image change.

### 9.8 Open questions for the owner (nothing here is legal advice)

1. **Patent exposure of publishing images** with an AVC encoder, HEVC decoding and AAC encoding
   (9.7). Whether to publish an image variant without libx264 and without the HEIC decoder, or to
   publish only the Dockerfile and let operators build, is a decision for the owner and counsel.
2. **The written offer needs a contact.** It uses the GitHub issue tracker. If the project wants a
   mailbox for it, add it to `SOURCE-OFFER.txt` before the first published image. GPL-3.0 section
   6(d) (offering the source at the same place as the binary) would also be met by attaching the
   Debian source packages to each release, which would remove the dependence on `snapshot.debian.org`;
   not done.
3. **GPL libraries loaded in-process by the decoder child** (9.4). The reasoning that this is
   compatible with AGPL-3.0 depends on every one of them being GPL-2.0-or-later or GPL-3.0; that
   was checked from the Debian `License:` fields, and a lawyer may want to confirm for fftw3,
   libimagequant, liblqr and poppler.
4. **Whether to build a smaller libvips** (no ImageMagick, poppler, librsvg, OpenSlide) for the
   image. It would cut both the attack surface and the GPL-in-process question, at the cost of
   maintaining a libvips build; it was left as the follow-up named in `security.md`.
5. **Alpine and Debian base images** carry their own GPL obligations. They are covered by the same
   offer; the web image's Go modules are listed by `caddy build-info` and may include MPL-2.0
   modules (file-level copyleft, unmodified); that was not checked module by module.
6. **ExifTool**, when it is added: Artistic or GPL, used as an executable; its HEIC, AVIF, PNG and
   MP4/MOV metadata *stripping* behaviour (a technical, not a licence, item in the risk register
   section 4) is still to be verified.

## 10. Deep-zoom tiles (OP-039)

Large photos (long edge over 4096 px) get a Deep Zoom (DZI-compatible) pyramid of 512 px tiles
with a 1 px overlap, made by libvips `dzsave` in the decoder child (no new library, no new
licence). Delivery and storage are in `server/README.md`, "Deep zoom"; this section records the
tile format decision and what it costs.

### 10.1 Format: WebP, quality 82, effort 2

Measured on the development machine (Windows, libvips 8.18 from `pyvips-binary`,
`VIPS_CONCURRENCY=1`, so one core; the machine was otherwise busy, so the times are upper bounds).
No camera files are committed or downloaded: the test pictures are landscape renders, upscaled,
with fractal texture and sensor-like grain added until a quality-92 JPEG of them has the entropy
of a camera JPEG (0.41 bytes per pixel at 24 MP: 9.9 MB; 0.40 at 60 MP: 24.0 MB). Sizes are of
every tile of every stored level (the one-tile level up to full size), before encryption (which
adds 16 bytes per 64 KiB).

| 24 MP, 6000 x 4000, 129 tiles | Time | Size |
|---|---|---|
| JPEG q85 | 1.3 s | 8.4 MB |
| JPEG q85, optimised Huffman | 1.9 to 2.6 s | 8.2 MB |
| JPEG q90 | 1.5 s | 12.4 MB |
| WebP q75 effort 2 | 5.7 s | 5.3 MB |
| WebP q80 effort 0 | 3.9 s | 6.6 MB |
| WebP q80 effort 2 | 6.0 s | 6.6 MB |
| WebP q80 effort 4 | 9.7 s | 6.3 MB |
| **WebP q82 effort 2 (chosen)** | **6.1 s** | **7.1 MB** (median tile 55 KB, largest 87 KB) |
| WebP q82 effort 3 | 11.5 s | 6.9 MB |
| WebP q82 effort 4 | 15.0 s | 6.9 MB |
| WebP q85 effort 2 | 6.9 s | 8.1 MB |

| 60 MP, 9504 x 6336, 346 tiles | Time | Size |
|---|---|---|
| JPEG q85, optimised Huffman | 5.0 s | 19.8 MB |
| **WebP q82 effort 2 (chosen)** | **18.1 s** | **17.1 MB** (median 54 KB, largest 98 KB) |
| WebP q82 effort 3 | 35 s | 16.5 MB |
| WebP q82 effort 4 | 34 s | 16.5 MB |

Quality at equal size, on a 2048 px crop at full resolution (luma PSNR and SSIM against the
source): WebP q80 effort 2 reaches 36.5 dB / 0.943 at 0.21 bytes per pixel; JPEG needs q85 and
0.31 bytes per pixel for the same (36.8 dB / 0.953), and JPEG q80 at WebP's size is visibly worse
(35.6 dB / 0.921). **WebP is about 30% smaller than JPEG at the same quality**, and every browser
the web client supports decodes it (the thumbnails and previews are WebP already).

Why not JPEG: three to four times faster to encode, but tiles are made once and stored for
years; a third more bucket space on every large photo costs more than a few seconds of one core
per photo. Why effort 2: efforts 3 and 4 take about twice as long for 3 to 4% fewer bytes. Why
q82: tiles are seen at 100% zoom, where q80 starts to smear grain; q85 costs 14% more for little
visible gain. AVIF would be smaller again but is far slower to encode (not measured here), and
its encoder in the Debian image (libaom through libheif) is a larger attack surface to run on every large photo.

Peak working set of the child: 87 MB at 24 MP and 143 MB at 60 MP (the JPEG decoder streams the
source; `dzsave` holds a few rows of tiles per level). The CI test
`tests/media/test_tiles.py::test_a_96_megapixel_photo_tiles_within_the_worker_limit` tiles
12000 x 8000 under the enforced `RLIMIT_AS` of the decoder (3 GiB plus the mapped file) and
prints the child's peak RSS.

### 10.2 Which picture of a RAW is tiled

1. The camera's own full-size JPEG, if the RAW embeds one at least 0.9 times the sensor's long
   edge (most Canon, Nikon, Sony, Fuji and Panasonic bodies): found by ranged reads as for the
   preview, so only that JPEG is decrypted and sent to the child. Its colours match the preview
   and the thumbnails, which are made from the same JPEG. Manifest `source: "embedded"`.
2. Otherwise LibRaw develops the sensor data at full resolution (half size if the full-size
   buffer, 16 bytes per pixel during development, would not fit the memory budget).
   `source: "demosaic"`.
3. Otherwise the largest embedded JPEG, if it is itself over the threshold; else the RAW gets no
   pyramid (the viewer stops at the 2048 px preview), and the job succeeds.

### 10.3 Safety

Tiles come out of the same sandboxed child, under the same address-space, CPU and pixel limits
as thumbnails, with a deadline of 120 s plus 2 s per megapixel. Metadata is not copied into tiles
(`keep=none`): no EXIF, GPS, XMP or ICC profile. The child streams the tiles to the worker after a
JSON header that the worker checks against the pyramid geometry it computes itself (count, size
of each tile, at most 4 MiB a tile); the worker encrypts as it reads, so the pyramid is never
whole in memory and never on disk in plaintext. A picture whose pyramid would exceed 4096 tiles
(over about 1 gigapixel) is tiled at half size, or quarter, until it fits.
