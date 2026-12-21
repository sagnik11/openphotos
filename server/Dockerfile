# syntax=docker/dockerfile:1
# Development-grade image for the OpenPhotos server. The production image (media tools, models,
# static web client, multi-arch) is a later issue.

FROM python:3.12-slim AS builder
# Verify the uv image tag before relying on it.
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /uvx /bin/
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
# Dependencies first, so this layer is cached until the lockfile changes.
COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev

FROM python:3.12-slim AS runtime
# Image decoding (OP-026, docs/design/codecs.md). libvips and libheif come from Debian and are
# linked dynamically (LGPL). HEIC decoding is libde265 (LGPL-3.0), AVIF is dav1d (BSD-2-Clause) with
# libaom as the fallback (BSD-2-Clause plus the AOM patent licence). The x265 HEVC encoder plugin
# is deliberately not installed: it is GPL-2.0 and nothing here encodes HEVC. With
# --no-install-recommends, no other encoder and no ImageMagick delegate comes along either.
# Video (OP-028): Debian's ffmpeg (a GPL build with libx264) runs only as a separate executable,
# one process per call; see docs/design/codecs.md section 6. Pinned to the 7.1 series of Debian 13.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        libvips42t64 \
        libheif-plugin-libde265 libheif-plugin-dav1d libheif-plugin-aomdec \
        ffmpeg=7:7.1.* \
    && rm -rf /var/lib/apt/lists/*
RUN groupadd --system --gid 10001 openphotos \
    && useradd --system --uid 10001 --gid openphotos --no-create-home openphotos
WORKDIR /app
COPY --from=builder --chown=openphotos:openphotos /app /app
COPY --chown=openphotos:openphotos alembic.ini ./
COPY --chown=openphotos:openphotos migrations ./migrations
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    OPENPHOTOS_HOST=0.0.0.0 \
    OPENPHOTOS_PORT=8080
# Fail the build if libvips cannot load HEIF/AVIF, and record what was installed (for OP-032).
RUN python -c "import pyvips; assert pyvips.type_find('VipsOperation', 'heifload_buffer'), 'no HEIF'" \
    && ffmpeg -hide_banner -encoders | grep -q libx264 \
    && (dpkg-query -W -f='${binary:Package} ${Version}\n' 'libvips*' 'libheif*' 'libde265*' 'libdav1d*' 'libaom*' \
        'ffmpeg' 'libav*' 'libsw*' 'libx264*' 'libx265*' 'libzimg*' 'libvpx*' 'libopus*' 'libmp3lame*' \
        > /usr/share/openphotos-native-components.txt || true) \
    && ffmpeg -version | sed -n '1p;2p' >> /usr/share/openphotos-native-components.txt
USER openphotos
EXPOSE 8080
CMD ["api"]
