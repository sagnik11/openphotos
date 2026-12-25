# syntax=docker/dockerfile:1
# OpenPhotos auth service image (Better Auth on Node). Used by compose.yml (production) and
# compose.dev.yml. Hardening notes: docs/self-hosting.md.
#
# The base image is pinned by the digest of its multi-arch index (verified on Docker Hub on
# 2026-12-21; Node 24 is the active LTS line). To update: look the tag up again, replace tag and
# digest together.
ARG NODE_IMAGE=node:24-trixie-slim@sha256:fc3d17e5f2086c620cceb5410af6a7b1e44e6e3079865fbd991101784c896fe6

# Compiles TypeScript with the full dependency tree.
FROM ${NODE_IMAGE} AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --ignore-scripts --no-audit --no-fund
COPY tsconfig.json tsconfig.build.json ./
COPY src ./src
RUN npm run build

# Production dependencies only. `npm ci --omit=dev` keeps Vitest, Vite and their trees because
# Vitest is an optional peer of better-auth (npm marks them devOptional); the prune script deletes
# everything the runtime dependencies do not need (see the script's header).
FROM ${NODE_IMAGE} AS deps
WORKDIR /app
COPY package.json package-lock.json ./
COPY scripts/prune-production.mjs ./scripts/
RUN --mount=type=cache,target=/root/.npm \
    set -eux; \
    npm ci --omit=dev --ignore-scripts --no-audit --no-fund; \
    node scripts/prune-production.mjs; \
    for pkg in vitest vite rolldown lightningcss typescript oxlint; do \
        test ! -e "node_modules/$pkg" || { echo "$pkg is still installed" >&2; exit 1; }; \
    done; \
    node -e "Promise.all(['better-auth','better-auth/node','@better-auth/passkey','@better-auth/mcp','@better-auth/cimd','@better-auth/cimd/node','@better-auth/oauth-provider','@node-rs/argon2','pg','zod'].map((m) => import(m))).then(() => console.log('runtime imports ok'))"

FROM ${NODE_IMAGE} AS runtime
# npm, npx, corepack and yarn are not used at run time; remove them (and their bundled packages).
RUN rm -rf /usr/local/lib/node_modules /usr/local/bin/npm /usr/local/bin/npx \
        /usr/local/bin/corepack /usr/local/bin/yarn /usr/local/bin/yarnpkg /opt/yarn-*
ENV NODE_ENV=production \
    OPENPHOTOS_AUTH_HOST=0.0.0.0 \
    OPENPHOTOS_AUTH_PORT=8081
WORKDIR /app
# Owned by root: the service user can read the code, not change it.
COPY package.json ./
COPY --from=deps /app/node_modules ./node_modules
COPY --from=build /app/dist ./dist
# The node image's unprivileged user (node, uid 1000).
USER 1000:1000
EXPOSE 8081
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=5 \
  CMD ["node", "-e", "fetch('http://127.0.0.1:8081/api/auth/health').then(r => process.exit(r.ok ? 0 : 1), () => process.exit(1))"]
CMD ["node", "dist/main.js"]
