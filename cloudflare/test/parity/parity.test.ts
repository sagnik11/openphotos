// Header parity with Caddy (vitest.parity.config.ts, .github/workflows/cloudflare-worker.yml).
//
// CI runs the real proxy image (deploy/web/Dockerfile, OPENPHOTOS_EDGE=direct) in front of a stub
// upstream (upstream.Caddyfile), records its answers to requests.json with
// scripts/collect-headers.mjs, and copies the image's /srv (the very build Caddy served) to
// ../dist. This test replays the same requests against the Worker, with fake containers that answer
// like the stub, and compares status codes and the security header set.
import { env } from 'cloudflare:workers';
import { describe, expect, it } from 'vitest';
import { handle } from '../../src/edge';
import { CACHE_REVALIDATE, DEFAULT_HEADERS, ENFORCED_HEADERS, SECURITY_HEADER_NAMES } from '../../src/policy';
import { fakeUpstreams, testEnv, type Service } from '../helpers';

interface Recorded {
  path: string;
  requestHeaders: Record<string, string>;
  status: number;
  headers: Record<string, string>;
}

const recorded = JSON.parse((env as unknown as { CADDY_HEADERS: string }).CADDY_HEADERS) as { asset: string; results: Recorded[] };

const PMTILES = new TextEncoder().encode('PMTiles parity stub: 64 bytes of a map archive, served in byte ranges.\n');

const CHALLENGE = 'Bearer resource_metadata="https://photos.example.com/.well-known/oauth-protected-resource/mcp"';

/** upstream.Caddyfile, as fake containers. */
function stub(request: Request, service: Service): Response {
  const path = new URL(request.url).pathname;
  const server = { server: 'Caddy' };
  if (service === 'api' && path === '/api/health') {
    return new Response('{"status":"ok","version":"parity"}', { headers: { ...server, 'content-type': 'application/json' } });
  }
  if (service === 'api' && path === '/mcp') {
    return new Response(null, { status: 401, headers: { ...server, 'www-authenticate': CHALLENGE, 'cache-control': 'no-store' } });
  }
  if (service === 'api' && path.startsWith('/.well-known/oauth-')) {
    return new Response('{"stub":true}', { headers: { ...server, 'content-type': 'application/json', 'cache-control': 'public, max-age=300' } });
  }
  if (service === 'auth' && path === '/api/auth/health') {
    return new Response('{"status":"ok"}', { headers: { ...server, 'content-type': 'application/json' } });
  }
  if (service === 'api' && path === '/api/maps/world.pmtiles') {
    const match = /^bytes=(\d+)-(\d+)$/.exec(request.headers.get('range') ?? '');
    if (match) {
      const [start, end] = [Number(match[1]), Number(match[2])];
      return new Response(PMTILES.slice(start, end + 1), {
        status: 206,
        headers: { ...server, 'accept-ranges': 'bytes', 'content-range': `bytes ${start}-${end}/${PMTILES.byteLength}` },
      });
    }
    return new Response(PMTILES, { headers: { ...server, 'accept-ranges': 'bytes' } });
  }
  return new Response(null, { status: 404, headers: server });
}

const isStatic = (path: string) => !/^\/(api\/|mcp$|\.well-known\/(oauth-|openid-configuration))/.test(path);
const POLICY: Record<string, string> = { ...DEFAULT_HEADERS, ...ENFORCED_HEADERS };

describe('the Worker sends what Caddy sends', () => {
  it('covers the paths the task names: /, an asset, /api/health, a PMTiles range', () => {
    const paths = recorded.results.map((r) => r.path);
    expect(paths).toEqual(expect.arrayContaining(['/', recorded.asset, '/api/health', '/api/maps/world.pmtiles']));
    expect(recorded.asset).toMatch(/^\/assets\//);
  });

  for (const caddy of recorded.results) {
    it(`GET ${caddy.path} ${JSON.stringify(caddy.requestHeaders)}`, async () => {
      const request = new Request(`https://photos.example.com${caddy.path}`, { headers: caddy.requestHeaders });
      const worker = await handle(request, testEnv, fakeUpstreams(stub).upstreams);
      await worker.body?.cancel();

      expect(worker.status, 'status').toBe(caddy.status);
      const caddyError = isStatic(caddy.path) && caddy.status === 404;
      for (const name of SECURITY_HEADER_NAMES) {
        // Deliberate: Caddy answers a missing file with an error response that skips its deferred
        // `header` block, so that 404 has no security headers and keeps `Server: Caddy`. The
        // Worker applies its policy to every response, as the Caddyfile's comment intends.
        const expected = caddyError ? (POLICY[name] ?? null) : (caddy.headers[name] ?? null);
        expect(worker.headers.get(name), name).toBe(expected);
      }

      const workerCache = worker.headers.get('cache-control');
      const caddyCache = caddy.headers['cache-control'] ?? null;
      if (caddy.path.endsWith('.pmtiles')) {
        // Deliberate: the Worker adds no-transform so Cloudflare never compresses a byte range.
        expect(workerCache).toBe(caddyCache ? `${caddyCache}, no-transform` : 'no-transform');
      } else if (isStatic(caddy.path) && caddy.status === 404) {
        // Deliberate: a missing asset is not cached (Caddy keeps its /assets/ header on the 404).
        expect(workerCache).toBe(CACHE_REVALIDATE);
      } else {
        expect(workerCache, 'cache-control').toBe(caddyCache);
      }
      if (caddy.headers['content-range']) {
        expect(worker.headers.get('content-range')).toBe(caddy.headers['content-range']);
      }
    });
  }
});
