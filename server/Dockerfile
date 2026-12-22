# syntax=docker/dockerfile:1
# OpenPhotos server image: the API (`api`, the default command), the job worker (`worker`), the
# admin CLI (`openphotos`) and the migrations (`alembic upgrade head`). Used by compose.yml
# (production) and compose.dev.yml. Hardening notes: docs/self-hosting.md.
#
# Base images are pinned by the digest of their multi-arch index (verified on Docker Hub and
# ghcr.io on 2026-12-21). To update: look the tag up again, replace tag and digest together.
ARG PYTHON_IMAGE=python:3.12-slim-trixie@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.9.30@sha256:538e0b39736e7feae937a65983e49d2ab75e1559d35041f9878b7b7e51de91e4

FROM ${UV_IMAGE} AS uv

FROM ${PYTHON_IMAGE} AS builder
COPY --from=uv /uv /uvx /bin/
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
# Dependencies first, so this layer is cached until the lockfile changes.
COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable

FROM ${PYTHON_IMAGE} AS runtime
# pg_dump and pg_restore for the encrypted database backups, one set for each major version a
# database may run: compose.yml has 16, PlanetScale 17 and 18. They must match the server: an older
# client refuses a newer server, and a newer one writes settings (transaction_timeout, from 17)
# that a 16 server rejects on restore. The server picks the set when it needs it
# (openphotos/backups/pg.py). Debian 13 ships only 17, so they come from the PostgreSQL project's
# apt repository (PGDG). Its signing key is vendored in docker/apt.postgresql.org.asc (fingerprint
# B97B 0AFC AA1A 47F0 44F2 44A0 7FCC 7D46 ACCC 4CF8, from
# https://www.postgresql.org/media/keys/ACCC4CF8.asc) instead of being fetched at build time. PGDG
# keeps a few point releases; when one of these is dropped the build fails: set it to the current
# one from https://apt.postgresql.org/pub/repos/apt/dists/trixie-pgdg/main/binary-amd64/Packages.
ARG PG16_CLIENT_VERSION=16.16-1.pgdg13+1
ARG PG17_CLIENT_VERSION=17.12-1.pgdg13+1
ARG PG18_CLIENT_VERSION=18.7-1.pgdg13+5
COPY docker/apt.postgresql.org.asc /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc
# Image decoding (OP-026, docs/design/codecs.md). libvips and libheif come from Debian and are
# linked dynamically (LGPL). HEIC decoding is libde265 (LGPL-3.0), AVIF is dav1d (BSD-2-Clause) with
# libaom as the fallback (BSD-2-Clause plus the AOM patent licence). The x265 HEVC encoder plugin
# is deliberately not installed: it is GPL-2.0 and nothing here encodes HEIC. No other libheif
# encoder plugin is installed either. libvips42t64 does hard-depend on ImageMagick's libmagickcore,
# poppler, librsvg and others (never reached from user data, docs/design/codecs.md section 9).
# Video (OP-028): Debian's ffmpeg (a GPL build with libx264 and libx265) runs only as a separate
# executable, one process per call; see docs/design/codecs.md sections 6 and 9. Pinned to the 7.1
# series of Debian 13. libx265 cannot be removed: it is a hard dependency of libavcodec61.
RUN set -eux; \
    . /etc/os-release; \
    test "$VERSION_CODENAME" = trixie; \
    printf '%s\n' \
        'Types: deb' \
        'URIs: https://apt.postgresql.org/pub/repos/apt' \
        "Suites: ${VERSION_CODENAME}-pgdg" \
        'Components: main' \
        'Signed-By: /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc' \
        > /etc/apt/sources.list.d/pgdg.sources; \
    apt-get update; \
    apt-get install -y --no-install-recommends \
        ca-certificates \
        libvips42t64 \
        libheif-plugin-libde265 libheif-plugin-dav1d libheif-plugin-aomdec \
        'ffmpeg=7:7.1.*' \
        "postgresql-client-16=${PG16_CLIENT_VERSION}" \
        "postgresql-client-17=${PG17_CLIENT_VERSION}" \
        "postgresql-client-18=${PG18_CLIENT_VERSION}"; \
    rm -rf /var/lib/apt/lists/*; \
    # pip is not needed at run time (the app runs from /app/.venv); drop it from the image.
    python -m pip uninstall -y pip; \
    groupadd --system --gid 10001 openphotos; \
    useradd --system --uid 10001 --gid openphotos --no-create-home --home-dir /nonexistent \
        --shell /usr/sbin/nologin openphotos; \
    # The API's ciphertext cache (OPENPHOTOS_CIPHERTEXT_CACHE_DIR in compose.yml) and a scratch
    # directory for platforms without a tmpfs (OPENPHOTOS_SCRATCH_DIR on Cloudflare Containers,
    # whose disk is ephemeral). They exist here, owned by the service user, so a volume mounted
    # on them, or the container's own fresh disk, starts out writable by that user.
    install -d -o 10001 -g 10001 -m 0700 /var/cache/openphotos /var/lib/openphotos/scratch
WORKDIR /app
# Code and migrations stay owned by root: the service user can read them, not change them.
COPY --from=builder /app/.venv /app/.venv
# Written offer of source for the GPL and LGPL components (OP-032, docs/design/codecs.md section 9).
COPY docker/SOURCE-OFFER.txt /usr/share/doc/openphotos/SOURCE-OFFER.txt
# The world basemap (zoom 0-5 PMTiles, OpenStreetMap data under the ODbL) and its glyphs, served by
# /api/maps (OP-044, server/README.md "Maps"). Checksum in assets/maps/world.json.
COPY assets/maps /usr/share/openphotos/maps
# The gazetteer behind place names (GeoNames, CC BY 4.0), built by scripts/build_gazetteer.py
# (OP-025, server/README.md "Places"). Checksum in assets/places/places.json.
COPY assets/places /usr/share/openphotos/places
COPY alembic.ini ./
COPY migrations ./migrations
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    OPENPHOTOS_HOST=0.0.0.0 \
    OPENPHOTOS_PORT=8080 \
    OPENPHOTOS_MAPS_DIR=/usr/share/openphotos/maps \
    OPENPHOTOS_PLACES_DIR=/usr/share/openphotos/places \
    OPENPHOTOS_PG_DUMP_PATH=/usr/lib/postgresql/{major}/bin/pg_dump \
    OPENPHOTOS_PG_RESTORE_PATH=/usr/lib/postgresql/{major}/bin/pg_restore \
    SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt
# Fail the build if libvips cannot load HEIF/AVIF, ffmpeg lacks libx264 or is a nonfree build, a
# HEIF encoder plugin or ImageMagick came along, a licence file is missing, or the client tools
# are not all there; record what was installed (OP-032). dpkg-query exits 1 when a pattern matches
# nothing; the list is still written. libx265 is in the list on purpose: Debian links it into
# ffmpeg (docs/design/codecs.md section 9), it is only the libheif x265 plugin that is absent.
RUN set -eux; \
    python -c "import pyvips; assert pyvips.type_find('VipsOperation', 'heifload_buffer'), 'no HEIF'"; \
    ffmpeg -hide_banner -encoders | grep -q libx264; \
    ffmpeg -hide_banner -encoders | grep -q libvpx-vp9; \
    ffmpeg -hide_banner -encoders | grep -q libopus; \
    # (a leading "!" does not trip "set -e", hence the explicit ifs)
    if ffmpeg -hide_banner -buildconf | grep -q -- --enable-nonfree; then \
        echo "ffmpeg is a nonfree build" >&2; exit 1; \
    fi; \
    for p in libheif-plugin-x265 libheif-plugin-aomenc libheif-plugin-rav1e libheif-plugin-svtenc imagemagick; do \
        if dpkg -s "$p" >/dev/null 2>&1; then echo "$p must not be installed" >&2; exit 1; fi; \
    done; \
    for d in ffmpeg libde265 libheif1 libvips42t64 libx264 libx265; do \
        set -- /usr/share/doc/${d}*/copyright; \
        test -s "$1" || { echo "no copyright file for $d" >&2; exit 1; }; \
    done; \
    for v in 16 17 18; do for t in pg_dump pg_restore; do \
        "/usr/lib/postgresql/$v/bin/$t" --version | grep -E "^$t \(PostgreSQL\) $v\."; \
    done; done; \
    # The gazetteer reads and is the one this version expects.
    python -c "from pathlib import Path; import os; from openphotos.places.gazetteer import load_gazetteer as g; assert g(Path(os.environ['OPENPHOTOS_PLACES_DIR'])).locate(48.8584, 2.2945).name == 'Paris'"; \
    # The system CA bundle: Postgres over verified TLS (sslmode=verify-full, PlanetScale) and the
    # bucket's HTTPS trust it. SSL_CERT_FILE points OpenSSL there, including the copy bundled
    # with psycopg's libpq (for sslrootcert=system).
    test -s "$SSL_CERT_FILE"; \
    python -c "from openphotos.db.session import system_ca_bundle as b; assert b() == '$SSL_CERT_FILE', b()"; \
    { dpkg-query -W -f='${binary:Package} ${Version}\n' \
        'libvips*' 'libheif*' 'libde265*' 'libdav1d*' 'libaom*' 'libraw*' 'libpoppler*' \
        'libmagick*' 'imagemagick*' 'libimagequant*' 'libfftw*' \
        'ffmpeg' 'libav*' 'libsw*' 'libx264*' 'libx265*' 'libzimg*' 'libvpx*' 'libopus*' 'libmp3lame*' \
        'postgresql-client*' 'libpq*' || true; } \
        | awk 'NF > 1' > /usr/share/openphotos-native-components.txt; \
    ffmpeg -version | grep -E '^(ffmpeg version|configuration:)' >> /usr/share/openphotos-native-components.txt
USER 10001:10001
# 8080: the API (OPENPHOTOS_PORT). The worker listens only when OPENPHOTOS_WORKER_HEALTH_PORT is set
# (GET /healthz, for Cloudflare Containers); the CLI and the migrations listen on nothing.
EXPOSE 8080
# The API's liveness (503 in key-error mode, see server/README.md). compose.yml turns it off for
# the worker and the one-shot services, which run the same image without a listener.
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/health', timeout=4)"]
CMD ["api"]
