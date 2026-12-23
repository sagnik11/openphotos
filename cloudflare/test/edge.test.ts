import { describe, expect, it } from 'vitest';
import { handle } from '../src/edge';
import type { Env } from '../src/env';
import { CONTENT_SECURITY_POLICY, DEFAULT_HEADERS, ENFORCED_HEADERS } from '../src/policy';
import { fakeUpstreams, MiB, send, testEnv, text, within } from './helpers';

function expectSecurityHeaders(response: Response): void {
  for (const [name, value] of Object.entries({ ...ENFORCED_HEADERS, ...DEFAULT_HEADERS })) {
    expect(response.headers.get(name), name).toBe(value);
  }
  expect(response.headers.has('server')).toBe(false);
}

describe('routing to the containers', () => {
  it('sends /api/auth/* to auth and the rest of /api/* to api', async () => {
    const fake = fakeUpstreams();
    await send('/api/auth/sign-in/email', { method: 'POST', body: '{}' }, fake);
    await send('/api/auth/get-session', undefined, fake);
    await send('/api/library', undefined, fake);
    await send('/api/auth', undefined, fake);
    expect(fake.calls.map((c) => [c.service, new URL(c.request.url).pathname])).toEqual([
      ['auth', '/api/auth/sign-in/email'],
      ['auth', '/api/auth/get-session'],
      ['api', '/api/library'],
      ['api', '/api/auth'],
    ]);
  });

  it('forwards method, path, query, cookies and body unchanged', async () => {
    const fake = fakeUpstreams(async (request) => Response.json({ body: await request.text() }));
    const response = await send(
      '/api/assets/query?limit=50&cursor=a%2Fb',
      { method: 'POST', body: '{"q":1}', headers: { cookie: '__Host-session=abc', 'content-type': 'application/json' } },
      fake,
    );
    expect(await response.json()).toEqual({ body: '{"q":1}' });
    const forwarded = fake.calls[0]!.request;
    expect(forwarded.method).toBe('POST');
    expect(forwarded.url).toBe('https://photos.example.com/api/assets/query?limit=50&cursor=a%2Fb');
    expect(forwarded.headers.get('cookie')).toBe('__Host-session=abc');
    expect(forwarded.headers.get('content-type')).toBe('application/json');
  });

  it('never forwards /api/internal/*, however it is spelled', async () => {
    const fake = fakeUpstreams();
    for (const path of ['/api/internal/x', '/API/Internal/x', '/api/%69nternal/x', '/api/internal']) {
      const response = await send(path, undefined, fake);
      expect(response.status, path).toBe(404);
      expectSecurityHeaders(response);
    }
    expect(fake.calls).toEqual([]);
  });

  it('answers 400 to malformed percent-encoding', async () => {
    const fake = fakeUpstreams();
    expect((await send('/api/%E0%A4%A', undefined, fake)).status).toBe(400);
    expect(fake.calls).toEqual([]);
  });

  it('passes upstream status codes, redirects and errors through', async () => {
    const fake = fakeUpstreams(() => new Response(null, { status: 302, headers: { location: '/somewhere' } }));
    const response = await send('/api/auth/callback', undefined, fake);
    expect(response.status).toBe(302);
    expect(response.headers.get('location')).toBe('/somewhere');
  });

  it('answers 502 when the container cannot be reached', async () => {
    const fake = fakeUpstreams(() => {
      throw new Error('Network connection lost.');
    });
    const response = await send('/api/library', undefined, fake);
    expect(response.status).toBe(502);
    expect(await response.text()).toBe('');
    expectSecurityHeaders(response);
  });

  it('answers 503 without starting anything while required secrets are missing', async () => {
    const fake = fakeUpstreams();
    const unconfigured = { ...testEnv, OPENPHOTOS_DATABASE_URL: undefined } as Env;
    const response = await send('/api/library', undefined, fake, unconfigured);
    expect(response.status).toBe(503);
    expect(fake.calls).toEqual([]);
    // The auth service does not need the master key.
    const withoutKey = { ...testEnv, OPENPHOTOS_MASTER_KEY: '' } as Env;
    expect((await send('/api/auth/get-session', undefined, fake, withoutKey)).status).toBe(200);
    expect((await send('/api/library', undefined, fake, withoutKey)).status).toBe(503);
    // The web client is still served.
    expect((await send('/', undefined, fake, unconfigured)).status).toBe(200);
  });
});

describe('client address and forwarding headers', () => {
  it('sets X-Forwarded-For and X-Real-IP from CF-Connecting-IP only, dropping client copies', async () => {
    const fake = fakeUpstreams();
    await send(
      '/api/library',
      {
        headers: {
          'cf-connecting-ip': '203.0.113.7',
          'x-forwarded-for': '198.51.100.1, 10.0.0.1',
          'x-real-ip': '198.51.100.1',
          forwarded: 'for=198.51.100.1;proto=http',
          'x-forwarded-proto': 'http',
          'x-forwarded-host': 'evil.example',
          'x-forwarded-port': '80',
          'true-client-ip': '198.51.100.1',
          'x-client-ip': '198.51.100.1',
          'x-openphotos-client-ip': '198.51.100.1',
          'cf-container-target-port': '8081',
          authorization: 'Bearer kept',
        },
      },
      fake,
    );
    const headers = fake.calls[0]!.request.headers;
    expect(headers.get('x-forwarded-for')).toBe('203.0.113.7');
    expect(headers.get('x-real-ip')).toBe('203.0.113.7');
    expect(headers.get('x-forwarded-proto')).toBe('https');
    expect(headers.get('x-forwarded-host')).toBe('photos.example.com');
    for (const name of ['forwarded', 'x-forwarded-port', 'true-client-ip', 'x-client-ip', 'x-openphotos-client-ip', 'cf-container-target-port', 'cf-connecting-ip']) {
      expect(headers.has(name), name).toBe(false);
    }
    expect(headers.get('authorization')).toBe('Bearer kept');
  });

  it('sends no client address at all when CF-Connecting-IP is missing', async () => {
    const fake = fakeUpstreams();
    await send('/api/library', { headers: { 'x-forwarded-for': '198.51.100.1', 'x-real-ip': '198.51.100.1' } }, fake);
    const headers = fake.calls[0]!.request.headers;
    expect(headers.has('x-forwarded-for')).toBe(false);
    expect(headers.has('x-real-ip')).toBe(false);
    expect(headers.get('x-forwarded-proto')).toBe('https');
  });

  it('drops hop-by-hop headers, including those named in Connection', async () => {
    const fake = fakeUpstreams();
    await send(
      '/api/library',
      { headers: { connection: 'keep-alive, x-hop', 'keep-alive': 'timeout=5', 'x-hop': 'secret', te: 'trailers', upgrade: 'websocket', 'proxy-authorization': 'Basic x' } },
      fake,
    );
    const headers = fake.calls[0]!.request.headers;
    for (const name of ['connection', 'keep-alive', 'x-hop', 'te', 'upgrade', 'proxy-authorization']) {
      expect(headers.has(name), name).toBe(false);
    }
  });
});

describe('security headers (deploy/Caddyfile header block)', () => {
  it('are on API responses; Server is removed; enforced values replace the upstream ones', async () => {
    const fake = fakeUpstreams(() =>
      Response.json({ status: 'ok' }, { headers: { server: 'uvicorn', 'x-frame-options': 'SAMEORIGIN', 'strict-transport-security': 'max-age=0' } }),
    );
    const response = await send('/api/health', undefined, fake);
    expectSecurityHeaders(response);
    expect(response.headers.has('cache-control')).toBe(false);
  });

  it("keep the media endpoint's stricter defaults (CSP, Referrer-Policy and friends are `?` fields)", async () => {
    const strict = {
      'content-security-policy': "default-src 'none'; sandbox",
      'referrer-policy': 'no-referrer',
      'cross-origin-resource-policy': 'same-site',
      'x-content-type-options': 'nosniff',
    };
    const fake = fakeUpstreams(() => new Response('bytes', { headers: { ...strict, 'content-type': 'image/webp' } }));
    const response = await send('/api/media/a1/thumb', undefined, fake);
    for (const [name, value] of Object.entries(strict)) expect(response.headers.get(name)).toBe(value);
    for (const [name, value] of Object.entries(ENFORCED_HEADERS)) expect(response.headers.get(name)).toBe(value);
  });

  it('are on the web client and on errors the edge produces', async () => {
    expectSecurityHeaders(await send('/'));
    expectSecurityHeaders(await send('/assets/index-abc123.js'));
    expectSecurityHeaders(await send('/', { method: 'POST' }));
    expect((await send('/')).headers.get('content-security-policy')).toBe(CONTENT_SECURITY_POLICY);
  });
});

describe('request body limits', () => {
  /** A body of the given declared length that never needs to exist in memory. */
  function declared(length: number): RequestInit {
    const { readable } = new FixedLengthStream(length);
    return { method: 'PUT', body: readable, headers: { 'content-length': String(length) } };
  }

  it('allow 16 MiB for an upload part and refuse more before forwarding', async () => {
    const fake = fakeUpstreams(async (request) => {
      await request.arrayBuffer();
      return Response.json({ ok: true });
    });
    const part = new Uint8Array(8 * MiB);
    const ok = await send('/api/uploads/u1/parts/1', { method: 'PUT', body: part, headers: { 'content-length': String(part.byteLength) } }, fake);
    expect(ok.status).toBe(200);
    expect(fake.calls[0]!.request.headers.get('content-length')).toBe(String(8 * MiB));

    const tooBig = await send('/api/uploads/u1/parts/2', declared(16 * MiB + 1), fake);
    expect(tooBig.status).toBe(413);
    expectSecurityHeaders(tooBig);
    expect(fake.calls).toHaveLength(1);
  });

  it('allow 1 MiB elsewhere, for /api/auth/* too', async () => {
    const fake = fakeUpstreams();
    for (const path of ['/api/albums', '/api/auth/sign-in/email', '/api/events', '/api/uploads/u1/parts/x']) {
      const response = await send(path, { ...declared(MiB + 1), method: 'POST' }, fake);
      expect(response.status, path).toBe(413);
    }
    // The upload-part limit is for PUT only.
    expect((await send('/api/uploads/u1/parts/1', { ...declared(MiB + 1), method: 'POST' }, fake)).status).toBe(413);
    expect(fake.calls).toEqual([]);
    const atLimit = await send('/api/albums', { method: 'POST', body: new Uint8Array(MiB) }, fake);
    expect(atLimit.status).toBe(200);
  });

  it('count a body of unknown length as it streams, and answer 413 when it passes the limit', async () => {
    const fake = fakeUpstreams(async (request) => {
      await request.arrayBuffer(); // fails once the edge cuts the body off
      return Response.json({ ok: true });
    });
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        for (let i = 0; i < 17; i++) controller.enqueue(new Uint8Array(64 * 1024));
        controller.close();
      },
    });
    const response = await send('/api/albums', { method: 'POST', body }, fake);
    expect(response.status).toBe(413);
  });

  it('let a body of unknown length under the limit through', async () => {
    const fake = fakeUpstreams(async (request) => Response.json({ size: (await request.arrayBuffer()).byteLength }));
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(new Uint8Array(1000));
        controller.enqueue(new Uint8Array(24));
        controller.close();
      },
    });
    const response = await send('/api/albums', { method: 'POST', body }, fake);
    expect(await response.json()).toEqual({ size: 1024 });
  });

  it('refuse a malformed Content-Length', async () => {
    const fake = fakeUpstreams();
    const response = await send('/api/albums', { method: 'POST', body: 'x', headers: { 'content-length': '-1' } }, fake);
    expect([400, 413]).toContain(response.status);
    expect(fake.calls).toEqual([]);
  });
});

describe('streaming pass-through (uploads, downloads, SSE, map tiles)', () => {
  const encoder = new TextEncoder();

  it('streams a response: the first bytes arrive while the container is still sending', async () => {
    let release!: () => void;
    const held = new Promise<void>((resolve) => (release = resolve));
    const fake = fakeUpstreams(
      () =>
        new Response(
          new ReadableStream<Uint8Array>({
            async start(controller) {
              controller.enqueue(encoder.encode('PK first part'));
              await held;
              controller.enqueue(encoder.encode(' second part'));
              controller.close();
            },
          }),
          { headers: { 'content-type': 'application/zip' } },
        ),
    );
    const response = await send('/api/downloads/token', undefined, fake);
    const reader = response.body!.getReader();
    const first = await within(reader.read(), 2_000, 'first chunk of a held-back response');
    expect(text(first.value)).toBe('PK first part');
    release();
    let rest = '';
    for (let chunk = await reader.read(); !chunk.done; chunk = await reader.read()) rest += text(chunk.value);
    expect(rest).toBe(' second part');
  });

  it('streams a request body: the container reads the first bytes before the client has sent the rest', async () => {
    let firstSeen!: (value: string) => void;
    const seen = new Promise<string>((resolve) => (firstSeen = resolve));
    const fake = fakeUpstreams(async (request) => {
      const reader = request.body!.getReader();
      const first = await reader.read();
      firstSeen(text(first.value));
      let size = first.value?.byteLength ?? 0;
      for (let chunk = await reader.read(); !chunk.done; chunk = await reader.read()) size += chunk.value.byteLength;
      return Response.json({ size });
    });
    const { readable, writable } = new TransformStream<Uint8Array, Uint8Array>();
    const writer = writable.getWriter();
    const pending = send('/api/uploads/u1/parts/1', { method: 'PUT', body: readable }, fake);
    void writer.write(encoder.encode('chunk-1'));
    expect(await within(seen, 2_000, 'first chunk of a request body still being sent')).toBe('chunk-1');
    await writer.write(new Uint8Array(1000));
    await writer.close();
    expect(await (await pending).json()).toEqual({ size: 1007 });
  });

  it('passes server-sent events through as they come, untransformed', async () => {
    let release!: () => void;
    const held = new Promise<void>((resolve) => (release = resolve));
    const fake = fakeUpstreams(
      () =>
        new Response(
          new ReadableStream<Uint8Array>({
            async start(controller) {
              controller.enqueue(encoder.encode('event: hello\ndata: {}\n\n'));
              await held;
              controller.enqueue(encoder.encode(': keep-alive\n\n'));
              controller.close();
            },
          }),
          { headers: { 'content-type': 'text/event-stream', 'cache-control': 'no-cache, no-transform', 'x-accel-buffering': 'no' } },
        ),
    );
    const response = await send('/api/events', { headers: { accept: 'text/event-stream' } }, fake);
    expect(response.headers.get('content-type')).toBe('text/event-stream');
    expect(response.headers.get('cache-control')).toBe('no-cache, no-transform');
    const reader = response.body!.getReader();
    expect(text((await within(reader.read(), 2_000, 'first event')).value)).toBe('event: hello\ndata: {}\n\n');
    release();
    expect(text((await reader.read()).value)).toBe(': keep-alive\n\n');
  });

  it('passes PMTiles range requests through byte for byte, never compressed or cached by the edge', async () => {
    const archive = new Uint8Array(256).map((_, i) => i);
    const fake = fakeUpstreams((request) => {
      const match = /^bytes=(\d+)-(\d+)$/.exec(request.headers.get('range') ?? '');
      if (!match) return new Response(archive, { headers: { 'accept-ranges': 'bytes' } });
      const [start, end] = [Number(match[1]), Number(match[2])];
      return new Response(archive.slice(start, end + 1), {
        status: 206,
        headers: {
          'content-type': 'application/octet-stream',
          'content-range': `bytes ${start}-${end}/${archive.length}`,
          'accept-ranges': 'bytes',
          'cache-control': 'private, max-age=31536000, immutable',
          etag: '"v1"',
        },
      });
    });
    const response = await send(
      '/api/maps/world.pmtiles',
      { headers: { range: 'bytes=16-31', 'accept-encoding': 'gzip, br', 'if-range': '"v1"' } },
      fake,
    );
    const forwarded = fake.calls[0]!.request.headers;
    expect(forwarded.get('range')).toBe('bytes=16-31');
    expect(forwarded.get('if-range')).toBe('"v1"');
    expect(response.status).toBe(206);
    expect(response.headers.get('content-range')).toBe('bytes 16-31/256');
    expect(response.headers.get('accept-ranges')).toBe('bytes');
    expect(response.headers.has('content-encoding')).toBe(false);
    expect(response.headers.get('cache-control')).toBe('private, max-age=31536000, immutable, no-transform');
    expect(Array.from(new Uint8Array(await response.arrayBuffer()))).toEqual(Array.from(archive.slice(16, 32)));
  });

  it('passes an answer that the api compressed on as it is, and tells the api what the browser accepts', async () => {
    const packed = new Uint8Array([0x1f, 0x8b, 8, 0, 0, 0, 0, 0, 1, 2, 3]);
    const fake = fakeUpstreams(
      () => new Response(packed, { headers: { 'content-type': 'application/json', 'content-encoding': 'gzip', vary: 'Accept-Encoding' } }),
    );
    const response = await send('/api/assets?limit=150', { headers: { 'accept-encoding': 'gzip, br' } }, fake);
    expect(fake.calls[0]!.request.headers.get('accept-encoding')).toBe('gzip, br');
    expect(response.headers.get('content-encoding')).toBe('gzip');
    expect(response.headers.get('vary')).toBe('Accept-Encoding');
    expect(new Uint8Array(await response.arrayBuffer())).toEqual(packed);
  });

  it('passes HEAD and conditional answers for media through', async () => {
    const fake = fakeUpstreams((request) =>
      request.headers.get('if-none-match') === '"v1"' ? new Response(null, { status: 304, headers: { etag: '"v1"' } }) : new Response('x'),
    );
    const response = await send('/api/maps/world.pmtiles', { headers: { 'if-none-match': '"v1"' } }, fake);
    expect(response.status).toBe(304);
    expect(response.headers.get('cache-control')).toBe('no-transform');
  });
});

describe('the web client (static assets)', () => {
  it('serves index.html at / with no-cache', async () => {
    const response = await send('/');
    expect(response.status).toBe(200);
    expect(response.headers.get('content-type')).toMatch(/^text\/html/);
    expect(response.headers.get('cache-control')).toBe('no-cache');
    expect(await response.text()).toContain('<div id="root">');
  });

  it('falls back to index.html for client-side routes', async () => {
    for (const path of ['/settings/keys', '/invite', '/albums/a1', '/api']) {
      const response = await send(path);
      expect(response.status, path).toBe(200);
      expect(response.headers.get('cache-control')).toBe('no-cache');
      expect(await response.text()).toContain('<div id="root">');
    }
  });

  it('serves hashed assets as immutable, and a missing one as a 404 (not index.html)', async () => {
    const asset = await send('/assets/index-abc123.js');
    expect(asset.status).toBe(200);
    expect(asset.headers.get('cache-control')).toBe('public, max-age=31536000, immutable');
    expect(await asset.text()).toContain('console.log');

    const missing = await send('/assets/gone-000000.js');
    expect(missing.status).toBe(404);
    expect(missing.headers.get('cache-control')).toBe('no-cache');
    expect(await missing.text()).not.toContain('<div id="root">');
  });

  it('serves other files of the build with no-cache', async () => {
    const response = await send('/favicon.svg');
    expect(response.status).toBe(200);
    expect(response.headers.get('cache-control')).toBe('no-cache');
  });

  it('answers HEAD without a body and refuses other methods', async () => {
    const head = await send('/', { method: 'HEAD' });
    expect(head.status).toBe(200);
    expect(await head.text()).toBe('');
    const post = await send('/settings', { method: 'POST', body: 'x' });
    expect(post.status).toBe(405);
    expect(post.headers.get('allow')).toBe('GET, HEAD');
  });

  it('revalidates with ETag', async () => {
    const first = await send('/assets/index-abc123.js');
    const etag = first.headers.get('etag');
    expect(etag).toBeTruthy();
    const again = await send('/assets/index-abc123.js', { headers: { 'if-none-match': etag! } });
    expect(again.status).toBe(304);
  });
});

describe('one origin, https only', () => {
  it('redirects http to https', async () => {
    const response = await send('http://photos.example.com/albums?x=1');
    expect(response.status).toBe(308);
    expect(response.headers.get('location')).toBe('https://photos.example.com/albums?x=1');
  });

  it('redirects other host names (the workers.dev address) to the public URL', async () => {
    const fake = fakeUpstreams();
    const response = await send('https://openphotos.someone.workers.dev/api/library?a=b', undefined, fake);
    expect(response.status).toBe(308);
    expect(response.headers.get('location')).toBe('https://photos.example.com/api/library?a=b');
    expect(fake.calls).toEqual([]);
  });

  it('leaves local wrangler dev alone', async () => {
    const response = await send('http://localhost:8787/');
    expect(response.status).toBe(200);
  });
});

describe('/api/health/worker', () => {
  it('is ok while the worker runs, starts or sleeps because nothing is due', async () => {
    for (const state of ['running', 'starting', 'asleep'] as const) {
      const response = await send('/api/health/worker', undefined, fakeUpstreams(undefined, async () => ({ state, lookout: 'ok' })));
      expect(response.status).toBe(200);
      expect(await response.json()).toEqual({ status: 'ok', state, lookout: 'ok' });
      expect(response.headers.get('cache-control')).toBe('no-store');
      expectSecurityHeaders(response);
    }
  });

  it('reports a bare fail, also when the check itself throws', async () => {
    const down = await send('/api/health/worker', undefined, fakeUpstreams(undefined, async () => ({ state: 'down' })));
    expect(down.status).toBe(503);
    expect(await down.json()).toEqual({ status: 'fail', state: 'down' });
    const broken = await send(
      '/api/health/worker',
      undefined,
      fakeUpstreams(undefined, async () => {
        throw new Error('database password is hunter2');
      }),
    );
    expect(broken.status).toBe(503);
    expect(await broken.text()).toBe('{"status":"fail","state":"down"}');
  });

  it('is never forwarded to the api', async () => {
    const fake = fakeUpstreams();
    await send('/api/health/worker', undefined, fake);
    expect(fake.calls).toEqual([]);
    expect(fake.wakes).toEqual([]);
    expect((await send('/api/health/worker', { method: 'POST' }, fake)).status).toBe(405);
  });
});

describe('waking the worker', () => {
  const marked = (service: string) => new Response(service, { headers: { 'x-openphotos-wake-worker': '1' } });

  it('follows an api response that says a job was queued, and hides that from the browser', async () => {
    const fake = fakeUpstreams((_request, service) => marked(service));
    const response = await send('/api/uploads/1/complete', { method: 'POST' }, fake);
    expect(await response.text()).toBe('api');
    expect(response.headers.has('x-openphotos-wake-worker')).toBe(false);
    expect(fake.wakes).toEqual([1]); // after the api answered: the job is committed
  });

  it('does not follow other responses, the auth service or a header of the client', async () => {
    const quiet = fakeUpstreams();
    await send('/api/library', { headers: { 'x-openphotos-wake-worker': '1' } }, quiet);
    expect(quiet.wakes).toEqual([]);
    const auth = fakeUpstreams((_request, service) => marked(service));
    const response = await send('/api/auth/get-session', undefined, auth);
    expect(auth.wakes).toEqual([]);
    expect(response.headers.has('x-openphotos-wake-worker')).toBe(false);
  });
});

describe('the deployed version', () => {
  const env = { ...testEnv, CF_VERSION_METADATA: { id: 'edge-1', tag: '', timestamp: '' } } as Env;

  it('is on the health responses, next to the one of the service that answered', async () => {
    const fake = fakeUpstreams(
      () => Response.json({ status: 'ok' }, { headers: { 'x-openphotos-service-version': 'object-1' } }),
      async () => ({ state: 'asleep', lookout: 'ok', version: 'object-1' }),
    );
    for (const path of ['/api/health', '/api/auth/health', '/api/health/worker']) {
      const response = await handle(new Request(`https://photos.example.com${path}`), env, fake.upstreams);
      expect(response.headers.get('x-openphotos-version'), path).toBe('edge-1');
      expect(response.headers.get('x-openphotos-service-version'), path).toBe('object-1');
      expect(await response.text()).not.toContain('object-1');
    }
  });

  it('is on no other response', async () => {
    const response = await handle(new Request('https://photos.example.com/api/library'), env, fakeUpstreams().upstreams);
    expect(response.headers.has('x-openphotos-version')).toBe(false);
  });
});
