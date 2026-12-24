// The rate limit of the two routes that every opening of the app asks for, signed in or not.
//
// Better Auth's limiter keeps its counters in Postgres: a read, a write and, after a quiet minute,
// a cleanup, one after the other and all before the route begins. With the database 230 ms away
// that was 0.7 s of every start. These routes give nobody a guess at a password, a link or a
// setup token, so their counters are kept in this process: the same limit, per auth process, and
// a flood of them no longer reaches the database at all. Every other route keeps its counters
// there (src/auth.ts, `rateLimit`).
import type { BetterAuthPlugin } from 'better-auth';
import { clientIp } from './client-ip.ts';

export const READ_ROUTES = ['/get-session', '/setup/status'] as const;

const WINDOW_MS = 60_000;
const MAX_REQUESTS = 100;
/** Addresses remembered at once; above it, those whose minute is over are forgotten. */
const MAX_KEYS = 10_000;

/** Counts a request of `key`. Null when it may pass, else the seconds until it may. */
export function createCounter({ windowMs = WINDOW_MS, max = MAX_REQUESTS, maxKeys = MAX_KEYS, now = Date.now } = {}): (key: string) => number | null {
  const seen = new Map<string, { count: number; until: number }>();
  return (key) => {
    const at = now();
    const entry = seen.get(key);
    if (entry && at < entry.until) {
      if (entry.count >= max) return Math.ceil((entry.until - at) / 1000);
      entry.count += 1;
      return null;
    }
    if (seen.size >= maxKeys) {
      for (const [other, { until }] of seen) if (at >= until) seen.delete(other);
      // Nothing was over: the oldest go, so the memory stays bounded.
      for (const other of seen.keys()) {
        if (seen.size < maxKeys) break;
        seen.delete(other);
      }
    }
    seen.delete(key);
    seen.set(key, { count: 1, until: at + windowMs });
    return null;
  };
}

export function readLimit({ basePath, enabled }: { basePath: string; enabled: boolean }): BetterAuthPlugin {
  const count = createCounter();
  const paths = new Set<string>(READ_ROUTES.map((route) => `${basePath}${route}`));
  return {
    id: 'openphotos-read-limit',
    async onRequest(request) {
      const { pathname } = new URL(request.url);
      if (!enabled || !paths.has(pathname)) return;
      const wait = count(`${clientIp(request.headers) ?? 'unknown'}|${pathname}`);
      if (wait === null) return;
      const body = JSON.stringify({ message: 'Too many requests. Please try again later.' });
      return { response: new Response(body, { status: 429, headers: { 'content-type': 'application/json', 'x-retry-after': String(wait) } }) };
    },
  };
}
