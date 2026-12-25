// Which service answers a request: the same split as deploy/Caddyfile.
//
//   /api/internal/*                  404, never forwarded (reserved, as in the Caddyfile)
//   /api/health/worker               the edge itself: bare ok/fail of the worker container
//   /api/auth/*                      auth container (Better Auth), 1 MiB bodies
//   PUT /api/uploads/{id}/parts/{n}  api container, 16 MiB bodies
//   PUT /api/uploads/file            the same (a small file as a whole)
//   /api/events, /api/events/*       api container, server-sent events
//   /api/*                           api container, 1 MiB bodies
//   /mcp                             api container, 1 MiB bodies: connected apps such as Claude
//   /.well-known/oauth-*,            the same: where such an app finds the sign-in. What the api does not
//   /.well-known/openid-config...    know is a 404 there, never the web client's index.html
//   everything else                  the web client (static assets, SPA fallback)
//
// Like Caddy's path matcher, matching is on the percent-decoded, lower-cased path, so
// /API/%69nternal/x is /api/internal/x. The request itself is forwarded unchanged.

import { BODY_LIMITS } from './policy';

export type Route =
  | { kind: 'bad-request' }
  | { kind: 'internal' }
  | { kind: 'worker-health' }
  | { kind: 'auth'; bodyLimit: number }
  | { kind: 'api'; bodyLimit: number; stream: 'events' | 'pmtiles' | 'default' }
  | { kind: 'static'; hashedAsset: boolean };

const UPLOAD_BODY = /^\/api\/uploads\/(?:file|[^/]+\/parts\/[0-9]+)$/;
const CONNECT = /^\/(?:mcp|\.well-known\/(?:oauth-|openid-configuration).*)$/s;
const PMTILES = /^\/api\/maps\/[^/]+\.pmtiles$/;

/** The path as matchers see it, or null if it is not valid percent-encoding. */
export function matchPath(pathname: string): string | null {
  try {
    return decodeURIComponent(pathname).toLowerCase();
  } catch {
    return null;
  }
}

export function classify(method: string, pathname: string): Route {
  const path = matchPath(pathname);
  if (path === null) return { kind: 'bad-request' };

  if (path === '/api/internal' || path.startsWith('/api/internal/')) return { kind: 'internal' };
  if (path === '/api/health/worker') return { kind: 'worker-health' };
  if (path.startsWith('/api/auth/')) return { kind: 'auth', bodyLimit: BODY_LIMITS.default };
  if (method === 'PUT' && UPLOAD_BODY.test(path)) {
    return { kind: 'api', bodyLimit: BODY_LIMITS.uploadPart, stream: 'default' };
  }
  if (path === '/api/events' || path.startsWith('/api/events/')) {
    return { kind: 'api', bodyLimit: BODY_LIMITS.default, stream: 'events' };
  }
  if (path.startsWith('/api/')) {
    return { kind: 'api', bodyLimit: BODY_LIMITS.default, stream: PMTILES.test(path) ? 'pmtiles' : 'default' };
  }
  if (CONNECT.test(path)) return { kind: 'api', bodyLimit: BODY_LIMITS.default, stream: 'default' };
  return { kind: 'static', hashedAsset: path.startsWith('/assets/') };
}
