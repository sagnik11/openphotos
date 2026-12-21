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

Debian's `libvips42t64` can pull in loaders for formats OpenPhotos never accepts (PDF through
poppler, SVG through librsvg, OpenSlide, ImageMagick and others). They are never reached from
user data: the decoder sniffs the magic bytes first and refuses anything but JPEG, PNG, WebP,
GIF, TIFF, HEIC/HEIF and AVIF, and the child runs with `VIPS_BLOCK_UNTRUSTED=1`, which makes
libvips refuse loaders it marks as untrusted. A smaller libvips build for the production image is
a possible hardening (OP-021).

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
* No H.264, HEVC or AAC *encoding* is part of this issue; the video proxy (OP-028) is separate and has
  its own switch (`OPENPHOTOS_VIDEO_PROXY=off`).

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

## 6. Open items for OP-032

* Record the exact versions and the full dependency list of `libvips42t64`, `libheif1` and the
  plugins in the published image (`/usr/share/openphotos-native-components.txt` has the versions).
* Decide whether to ship a "no patent-encumbered codecs" image variant (no `libde265`).
* Confirm the licence of each Debian package against its `copyright` file (the table above is
  from the upstream projects).
* Windows wheel: confirm whether HEIC decodes at all.
