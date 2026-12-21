#!/usr/bin/env bash
# Dumps what an OpenPhotos image really contains (packages, licences, codec build) into a
# directory, for the "Image inventory" workflow (OP-032, docs/design/codecs.md section 9).
# Usage: scripts/image-inventory.sh <server|auth|web> <image> <outdir>
# Exits non-zero when a licensing invariant is broken (see the checks under "server").
set -euo pipefail
kind=$1 image=$2 out=$3
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$out"
# run <entrypoint> <args...>: one container, removed afterwards.
run() { docker run --rm --entrypoint "$1" "$image" "${@:2}"; }

case "$kind" in
server)
  # Debian packages with versions and source packages, then the "License:" stanzas of each
  # package's copyright file.
  run dpkg-query -W -f='${binary:Package}\t${Version}\t${source:Package}\t${source:Version}\n' |
    sort > "$out/dpkg-packages.tsv"
  run sh -c '
    for p in $(dpkg-query -W -f="\${binary:Package}\n" | sort); do
      f=/usr/share/doc/${p%%:*}/copyright
      if [ -f "$f" ]; then
        l=$(grep -h "^License:" "$f" | sed "s/^License: *//" | sort -u | tr "\n" ";")
        echo "$p|${l:-see copyright file}"
      else
        echo "$p|NO COPYRIGHT FILE"
      fi
    done
  ' > "$out/dpkg-licences.txt"
  run cat /usr/share/openphotos-native-components.txt > "$out/native-components.txt"
  run ffmpeg -hide_banner -version > "$out/ffmpeg-version.txt"
  run ffmpeg -hide_banner -buildconf > "$out/ffmpeg-buildconf.txt"
  run ffmpeg -hide_banner -encoders > "$out/ffmpeg-encoders.txt"
  run ffmpeg -hide_banner -decoders > "$out/ffmpeg-decoders.txt"
  run sh -c 'ldd "$(command -v ffmpeg)" | sed "s/ (0x.*//" | sort' > "$out/ffmpeg-ldd.txt"
  run sh -c '
    echo "# libheif plugins"; ls /usr/lib/*/libheif/plugins 2>/dev/null || true
    echo "# libvips needed libraries"; ldd /usr/lib/*/libvips.so.42 | sed "s/ (0x.*//" | sort
  ' > "$out/libheif-plugins-and-libvips-ldd.txt"
  docker run --rm --entrypoint python -v "$here/image_inventory.py:/tmp/inventory.py:ro" \
    "$image" /tmp/inventory.py > "$out/python-licences.md"
  run sh -c 'ls -l /usr/share/doc/openphotos/ /usr/share/common-licenses/ 2>&1' > "$out/licence-files.txt"

  # Invariants.
  if grep -q -- '--enable-nonfree' "$out/ffmpeg-buildconf.txt"; then
    echo "::error::ffmpeg in the image is a nonfree build and cannot be redistributed"
    exit 1
  fi
  banned='^(libheif-plugin-(x265|aomenc|rav1e|svtenc|kvazaar)|imagemagick|libmagick)'
  if grep -qE "$banned" "$out/dpkg-packages.tsv"; then
    echo "::error::an encoder plugin or ImageMagick is installed that the image must not ship"
    grep -E "$banned" "$out/dpkg-packages.tsv"
    exit 1
  fi
  grep -q '"libraw"' "$out/python-licences.md" || { echo "::error::rawpy did not report LibRaw"; exit 1; }
  grep -q '"DEMOSAIC_PACK_GPL2": false' "$out/python-licences.md" || { echo "::error::LibRaw has the GPL2 demosaic pack"; exit 1; }
  grep -q '"DEMOSAIC_PACK_GPL3": false' "$out/python-licences.md" || { echo "::error::LibRaw has the GPL3 demosaic pack"; exit 1; }
  grep -q 'SOURCE-OFFER.txt' "$out/licence-files.txt" || { echo "::error::source offer missing from the image"; exit 1; }
  ;;
auth)
  run node -e '
    const fs = require("fs"), path = require("path");
    const rows = [];
    const walk = (dir) => {
      for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
        if (!e.isDirectory() || e.name === ".bin") continue;
        const p = path.join(dir, e.name);
        if (e.name.startsWith("@")) { walk(p); continue; }
        try {
          const j = JSON.parse(fs.readFileSync(path.join(p, "package.json"), "utf8"));
          const l = typeof j.license === "string" ? j.license : JSON.stringify(j.license ?? j.licenses ?? "UNKNOWN");
          rows.push(j.name + "@" + j.version + "\t" + l);
        } catch {}
        if (fs.existsSync(path.join(p, "node_modules"))) walk(path.join(p, "node_modules"));
      }
    };
    walk("/app/node_modules");
    console.log(rows.sort().join("\n"));
  ' > "$out/npm-licences.tsv"
  run dpkg-query -W -f='${binary:Package}\t${Version}\n' | sort > "$out/dpkg-packages.tsv"
  run node -p 'process.version + " " + JSON.stringify(process.versions)' > "$out/node-versions.txt"
  ;;
web)
  # Alpine (Caddy image). `apk info -a` prints description, licence, size and files per package.
  run apk list --installed > "$out/apk-installed.txt"
  run apk info -a > "$out/apk-info-all.txt"
  run caddy version > "$out/caddy-version.txt"
  run caddy build-info > "$out/caddy-build-info.txt" 2>&1 || true
  ;;
*) echo "unknown kind $kind" >&2; exit 2 ;;
esac
echo "inventory written to $out"
ls -l "$out"
