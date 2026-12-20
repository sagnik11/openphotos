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
USER openphotos
EXPOSE 8080
CMD ["api"]
