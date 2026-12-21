# Image codecs and decoders: choices and licences

Status: written with OP-026 (thumbnails and previews). It is the input for OP-032 (codec and
decoder licence review); nothing here is legal advice, and every "verify" is still to be closed
against the exact versions in the published image.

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
| libvips | LGPL-2.1-or-later | decode, resize, WebP encode | Debian's build may also link other GPL-compatible libraries (for example libimagequant, GPL-3.0-or-later, used for PNG palette output). All are compatible with AGPL-3.0 (GPL-3.0 section 13 and LGPL-2.1 section 3 allow it). Verify the dependency list of the installed `libvips42t64` for OP-032. |
| libheif | LGPL-3.0-or-later | HEIF/HEIC/AVIF container | Decode only. Codecs are plugins in Debian 13 (`libheif-plugin-*`). |
| libde265 | LGPL-3.0-or-later | HEVC decoder (HEIC) | Patent note below. |
| dav1d | BSD-2-Clause | AV1 decoder (AVIF) | First choice for AVIF. |
| libaom | BSD-2-Clause plus the AOMedia patent licence 1.0 | AV1 decoder (fallback) | Installed as `libheif-plugin-aomdec` (decoder only). |
| libjpeg-turbo | IJG and BSD-3-Clause | JPEG | |
| libwebp | BSD-3-Clause | WebP decode and encode | Derivatives are WebP. |
| libpng, libtiff, GIF reader | libpng-2.0, libtiff, MIT | PNG, TIFF, GIF | |
| lcms2, glib, libexif, orc | MIT, LGPL-2.1+, LGPL-2.1+, BSD-2-Clause | colour management and support | |

**Not installed on purpose:** `x265` (GPL-2.0-or-later, HEVC encoder) and every encoder plugin
(`libheif-plugin-x265`, `-aomenc`, `-rav1e`, `-svtenc`), and ImageMagick. OpenPhotos decodes HEIC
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
[security.md](./security.md#5-known-gaps).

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
  whether that needs a licence is for OP-032 and the operator's counsel to decide.
  Operators in jurisdictions or organisations where that is a concern can build the image without
  `libheif-plugin-libde265`: HEIC then fails with `preview_status = failed` and `preview_error =
  unsupported`, and everything else keeps working (originals are stored untouched either way).
* **AVIF is AV1.** AOMedia's patent licence is royalty free and covers decoders (libaom, dav1d).
  Some claims by non-members are public (Sisvel's AV1 pool); verify for OP-032.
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
builds ffmpeg with `--enable-gpl --enable-version3` and, among others, **libx264** (H.264 encoder,
GPL-2.0-or-later), **libx265** (HEVC encoder, GPL-2.0-or-later; linked, never used by OpenPhotos),
libzimg (HDR tone mapping, WTFPL-2.0), libvpx, libaom, dav1d, libopus and libmp3lame. The binary as
a whole is therefore **GPL-3.0-or-later**; the ffmpeg source files themselves are LGPL-2.1-or-later
and GPL-2.0-or-later. The image records the Debian package versions and the first two lines of
`ffmpeg -version` (which include the `configuration:` line) in
`/usr/share/openphotos-native-components.txt`, and the build fails if the encoder list has no
libx264. Verify the flags against the published image for OP-032.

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
  GPL-2.0-*only* code, which cannot be combined with AGPL-3.0; Debian's ffmpeg is built under
  version 3 (`--enable-version3`), and x264 and x265 are "or later". We link nothing, so the
  question does not arise for the Python code.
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
  `snapshot.debian.org` and `deb-src`. OP-032 settles the wording of that offer and checks it holds
  for the life of each published tag (GPL-3.0 section 6(b) asks for three years).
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
  original. Shipping this as a second image variant is an OP-032 decision; the code needs no change
  for it.

### 6.3 Patents

* **H.264 (AVC).** Encoding with libx264 happens on the operator's own server for the operator's
  own files; this project sells, broadcasts and distributes no H.264 stream. Via LA (the AVC pool)
  licenses makers of encoders and decoders and distributors of such products; the x264 project
  distributes source only and leaves licences to those who ship binaries. Publishing an image that
  contains a compiled encoder is a distribution of an AVC encoder: whether that needs a licence
  depends on the jurisdiction and on the patents still in force (the oldest AVC patents have
  expired; some run to about 2030). We make no claim either way. **For OP-032 and counsel.**
  `OPENPHOTOS_VIDEO_PROXY=off` removes all H.264 *encoding* from a running instance.
* **AAC.** AAC-LC is encoded with ffmpeg's native encoder. The core AAC-LC patents (Via LA's AAC
  pool) are largely expired; HE-AAC and later profiles are not encoded. Verify for OP-032.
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
ffmpeg off the network), and only four demuxers (MP4/MOV/3GP, Matroska/WebM, AVI, MPEG-TS) are
ever selected, by magic bytes and `-f`, which keeps playlists, `concat` scripts and other text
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
| libvips's own RAW loader | None exists: libvips has no LibRaw loader (its `rawload` reads headerless pixel data). RAW files reach libvips only through ImageMagick's delegates, and the image installs no ImageMagick (section 2) and the child sets `VIPS_BLOCK_UNTRUSTED`. Rejected. |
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
  exact versions are in `uv.lock`). OP-032 settles the wording.
* **CDDL-1.0 option.** If LGPL-2.1 were ever a problem (it is not an AGPL-compatibility issue,
  since AGPL-3.0 works may link LGPL libraries dynamically), LibRaw can be taken under CDDL-1.0:
  file-level copyleft, no restriction on the larger work. Either way the answer is the same for
  us, which is why the choice is documented here rather than made in code.
* **No GPL code is added.** The demosaic packs (GPL-2.0 and GPL-3.0) are off in the wheel; if an
  operator builds `rawpy` against a LibRaw with them enabled, the combined binary is theirs.
* **Camera patents and maker colour data.** LibRaw decodes the file formats; it embeds no
  camera maker's patents or ICC profiles of ours. DNG is an open specification (Adobe grants a
  royalty-free patent licence for it). Verify for OP-032 that nothing in the Canon CR3 (C-RAW)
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

* Record the exact versions and the full dependency list of `libvips42t64`, `libheif1` and the
  plugins in the published image (`/usr/share/openphotos-native-components.txt` has the versions).
* Decide whether to ship a "no patent-encumbered codecs" image variant (no `libde265`).
* Confirm the licence of each Debian package against its `copyright` file (the table above is
  from the upstream projects).
* Windows wheel: confirm whether HEIC decodes at all.
* Video (section 6): the wording and duration of the source offer for the GPL packages in a published
  image; whether to publish an LGPL-only image variant without libx264; the AVC and AAC patent
  position for an image that contains an encoder; the exact `ffmpeg -version` configuration of the
  published image.
* RAW (section 7): confirm the LibRaw and OpenMP licence texts shipped in the `rawpy` and `numpy`
  wheels of the exact versions in `uv.lock`; the wording of the source offer for LibRaw; whether the
  CR3 C-RAW path needs any patent position.
