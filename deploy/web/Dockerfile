# syntax=docker/dockerfile:1
# The `proxy` service of compose.yml: Caddy serving the built web client and routing /api/auth/* and
# /api/* to the auth service and the API (deploy/Caddyfile). Build from the repository root:
#   docker build -f deploy/web/Dockerfile -t openphotos-web .
#
# Base images are pinned by the digest of their multi-arch index (verified on Docker Hub on
# 2026-12-21). To update: look the tag up again, replace tag and digest together.
ARG NODE_IMAGE=node:24-trixie-slim@sha256:fc3d17e5f2086c620cceb5410af6a7b1e44e6e3079865fbd991101784c896fe6
ARG CADDY_IMAGE=caddy:2.11.9@sha256:ba5419d52b77fc3e52d78418342ed27f009d9d36dbae790d12a5dfbbde1b4ab7

FROM ${NODE_IMAGE} AS build
WORKDIR /src
COPY package.json package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --ignore-scripts --no-audit --no-fund
COPY index.html vite.config.ts tsconfig.json tsconfig.app.json tsconfig.node.json ./
COPY public ./public
COPY src ./src
RUN npm run build

FROM ${CADDY_IMAGE} AS runtime
# The official image gives the binary cap_net_bind_service (permitted set). It is not needed: the
# container runs as a non-root user with every capability dropped and binds 80 and 443 through the
# net.ipv4.ip_unprivileged_port_start sysctl set in compose.yml. curl stays for the healthcheck.
# `apk upgrade` applies the Alpine branch's security updates that landed after the pinned image was
# built (for example zlib CVE-2026-4738, fixed in 1.4-r0, in the 2.11.9 image of 2026-12-11); the
# Grype gate in CI fails on fixable criticals otherwise. It only moves within the image's branch.
RUN set -eux; \
    apk upgrade --no-cache; \
    setcap -r /usr/bin/caddy; \
    addgroup -S -g 10002 openphotos; \
    adduser -S -D -H -u 10002 -G openphotos -h /nonexistent -s /sbin/nologin openphotos; \
    mkdir -p /data/caddy /config/caddy; \
    chown -R 10002:10002 /data /config
COPY deploy/Caddyfile /etc/caddy/Caddyfile
# Edge modes, selected with OPENPHOTOS_EDGE (deploy/Caddyfile, docs/self-hosting.md section 15).
COPY deploy/edge /etc/caddy/edge
COPY --from=build /src/dist /srv
USER 10002:10002
# Plain-http health endpoint on 127.0.0.1:2020, defined in the Caddyfile.
HEALTHCHECK --interval=15s --timeout=3s --start-period=20s --retries=3 \
  CMD ["curl", "-fsS", "-o", "/dev/null", "http://127.0.0.1:2020/healthz"]
CMD ["caddy", "run", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile"]
