# syntax=docker/dockerfile:1
# Development-grade image for the OpenPhotos auth service (Better Auth on Node). The production
# image set (multi-arch, reverse proxy) is OP-021.

# Verify the tag before relying on it. Node 24 is the current LTS line.
FROM node:24-bookworm-slim AS builder
WORKDIR /app
COPY package.json package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci
COPY tsconfig.json tsconfig.build.json ./
COPY src ./src
RUN npm run build && npm prune --omit=dev

FROM node:24-bookworm-slim AS runtime
ENV NODE_ENV=production \
    OPENPHOTOS_AUTH_HOST=0.0.0.0 \
    OPENPHOTOS_AUTH_PORT=8081
WORKDIR /app
COPY --from=builder --chown=node:node /app/package.json ./
COPY --from=builder --chown=node:node /app/node_modules ./node_modules
COPY --from=builder --chown=node:node /app/dist ./dist
# The node image's unprivileged user (uid 1000).
USER node
EXPOSE 8081
HEALTHCHECK --interval=10s --timeout=3s --retries=5 \
  CMD ["node", "-e", "fetch('http://127.0.0.1:8081/api/auth/health').then(r => process.exit(r.ok ? 0 : 1), () => process.exit(1))"]
CMD ["node", "dist/main.js"]
