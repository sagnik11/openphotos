// The edge: what deploy/Caddyfile does on a VPS, as a Worker in front of the containers.
//
// Every request runs through this Worker (assets.run_worker_first = true), so one code path sets
// the security headers, the client address and the body limits for the web client and the API
// alike, and the tests cover all of it.
//
// Bodies are never read here. Request bodies (8 MiB upload parts) and responses (originals, video,
// ZIP downloads, PMTiles ranges, the SSE stream) are passed on as streams, so the Worker's 128 MB
// memory limit does not bound a transfer.

import type { WorkerStatus } from './containers';
import { missingSettings, type Env } from './env';
import {
  CACHE_HASHED_ASSET,
  CACHE_REVALIDATE,
  DEFAULT_HEADERS,
  DROPPED_REQUEST_HEADERS,
  ENFORCED_HEADERS,
  HEALTH_PATHS,
  REMOVED_RESPONSE_HEADERS,
  SERVICE_VERSION_HEADER,
  VERSION_HEADER,
  WAKE_HEADER,
} from './policy';
import { classify, type Route } from './routing';

/** Anything that answers fetch(): a container's Durable Object stub, or a fake in the tests. */
export interface Upstream {
  fetch(request: Request): Promise<Response>;
}

export interface Upstreams {
  auth(): Upstream;
  api(): Upstream;
  /** What the worker container is doing. Must not start it. */
  workerStatus(): Promise<WorkerStatus>;
  /** Starts the worker container if it sleeps: the api queued a job. Returns at once. */
  wakeWorker(): void;
}

export async function handle(request: Request, env: Env, upstreams: Upstreams): Promise<Response> {
  const url = new URL(request.url);
  const redirect = canonicalRedirect(url, env.OPENPHOTOS_PUBLIC_URL);
  if (redirect) return redirect;

  const route = classify(request.method, url.pathname);
  let response: Response;
  switch (route.kind) {
    case 'bad-request':
      response = empty(400);
      break;
    case 'internal':
      // Reserved for server-to-server routes; never reachable from outside (as in the Caddyfile).
      response = empty(404);
      break;
    case 'worker-health':
      response = await workerHealth(request, upstreams);
      break;
    case 'auth':
    case 'api':
      response = await forward(request, url, env, route, upstreams);
      break;
    case 'static':
      response = await serveStatic(request, url, env, route.hashedAsset);
      break;
  }
  const finished = finish(response, route);
  const version = env.CF_VERSION_METADATA?.id;
  if (version && HEALTH_PATHS.has(url.pathname)) finished.headers.set(VERSION_HEADER, version);
  return finished;
}

/**
 * Caddy redirects http to https and serves only OPENPHOTOS_DOMAIN. Here: http becomes https, and a
 * request for another host name (the workers.dev address, say) goes to the public URL, so cookies,
 * passkeys and the auth service's origin check all see one origin. Local `wrangler dev` is exempt.
 */
function canonicalRedirect(url: URL, publicUrl: string | undefined): Response | null {
  if (url.hostname === 'localhost' || url.hostname === '127.0.0.1') return null;
  let target: URL | null = null;
  if (publicUrl) {
    try {
      const canonical = new URL(publicUrl);
      if (url.host !== canonical.host || url.protocol !== 'https:') {
        target = new URL(url.pathname + url.search, canonical.origin);
        target.protocol = 'https:';
      }
    } catch {
      // A malformed OPENPHOTOS_PUBLIC_URL: the containers refuse to start; serve as is.
    }
  }
  if (!target && url.protocol === 'http:') {
    target = new URL(url.href);
    target.protocol = 'https:';
  }
  return target ? new Response(null, { status: 308, headers: { location: target.href } }) : null;
}

function empty(status: number, headers?: HeadersInit): Response {
  return new Response(null, { status, headers });
}

async function workerHealth(request: Request, upstreams: Upstreams): Promise<Response> {
  if (request.method !== 'GET' && request.method !== 'HEAD') return empty(405, { allow: 'GET, HEAD' });
  let status: WorkerStatus = { state: 'down' };
  try {
    status = await upstreams.workerStatus();
  } catch (error) {
    console.error('worker health check failed', error);
  }
  // Asleep because nothing is due, or starting, is as good as running. Bare words and nothing else:
  // no job counts, no error text. (The version is Cloudflare's id of the deployment, in a header.)
  const { version, ...shown } = status;
  const ok = shown.state !== 'down';
  const body = request.method === 'HEAD' ? null : JSON.stringify({ status: ok ? 'ok' : 'fail', ...shown });
  const headers = new Headers({ 'content-type': 'application/json', 'cache-control': 'no-store' });
  if (version) headers.set(SERVICE_VERSION_HEADER, version);
  return new Response(body, { status: ok ? 200 : 503, headers });
}

class BodyTooLarge extends Error {}

/**
 * The request as the container receives it: client-supplied forwarding and hop-by-hop headers
 * dropped, X-Forwarded-For and X-Real-IP set from CF-Connecting-IP (which Cloudflare's edge writes
 * and a client cannot), X-Forwarded-Proto https, X-Forwarded-Host the public host.
 */
export function upstreamHeaders(request: Request, url: URL): Headers {
  const headers = new Headers(request.headers);
  // Headers named in Connection are hop-by-hop as well.
  for (const token of (request.headers.get('connection') ?? '').split(',')) {
    const name = token.trim().toLowerCase();
    if (name) headers.delete(name);
  }
  for (const name of DROPPED_REQUEST_HEADERS) headers.delete(name);
  const clientIp = request.headers.get('cf-connecting-ip')?.trim();
  if (clientIp) {
    headers.set('x-forwarded-for', clientIp);
    headers.set('x-real-ip', clientIp);
  }
  headers.set('x-forwarded-proto', 'https');
  headers.set('x-forwarded-host', url.host);
  return headers;
}

/** Counts bytes of a body of unknown length and fails it once it passes the limit. */
function limitBody(body: ReadableStream<Uint8Array>, limit: number, exceeded: { value: boolean }): ReadableStream<Uint8Array> {
  let seen = 0;
  return body.pipeThrough(
    new TransformStream<Uint8Array, Uint8Array>({
      transform(chunk, controller) {
        seen += chunk.byteLength;
        if (seen > limit) {
          exceeded.value = true;
          controller.error(new BodyTooLarge(`request body over ${limit} bytes`));
          return;
        }
        controller.enqueue(chunk);
      },
    }),
  );
}

async function forward(
  request: Request,
  url: URL,
  env: Env,
  route: Extract<Route, { kind: 'auth' | 'api' }>,
  upstreams: Upstreams,
): Promise<Response> {
  const missing = missingSettings(env, route.kind);
  if (missing.length > 0) {
    console.error(`not configured: set ${missing.join(', ')} (docs/deploy-cloudflare.md)`);
    return empty(503, { 'retry-after': '60' });
  }

  // Body limit. A declared length is checked before anything is forwarded, and the body then goes
  // on untouched (its length stays known to the container). A body of unknown length is counted
  // as it streams through.
  const exceeded = { value: false };
  let body: ReadableStream<Uint8Array> | null = null;
  if (request.method !== 'GET' && request.method !== 'HEAD' && request.body) {
    const declared = request.headers.get('content-length');
    if (declared !== null) {
      const length = Number(declared);
      if (!Number.isSafeInteger(length) || length < 0) return empty(400);
      if (length > route.bodyLimit) return empty(413);
      body = request.body;
    } else {
      body = limitBody(request.body, route.bodyLimit, exceeded);
    }
  }

  const upstreamRequest = new Request(url.href, {
    method: request.method,
    headers: upstreamHeaders(request, url),
    body,
    redirect: 'manual',
  });
  const upstream = route.kind === 'auth' ? upstreams.auth() : upstreams.api();
  try {
    const response = await upstream.fetch(upstreamRequest);
    if (route.kind === 'api' && response.headers.has(WAKE_HEADER)) upstreams.wakeWorker();
    return response;
  } catch (error) {
    if (exceeded.value) return empty(413);
    console.error(`${route.kind} upstream failed`, error);
    return empty(502);
  }
}

const READ_METHODS = new Set(['GET', 'HEAD']);

/**
 * The web client from Workers Static Assets. As in the Caddyfile: client-side routes get
 * index.html, a missing /assets/ file stays a 404, only GET and HEAD.
 */
async function serveStatic(request: Request, url: URL, env: Env, hashedAsset: boolean): Promise<Response> {
  if (!READ_METHODS.has(request.method)) return empty(405, { allow: 'GET, HEAD' });
  const init = { method: request.method, headers: request.headers };
  const response = await env.ASSETS.fetch(new Request(url.href, init));
  if (response.status !== 404 || hashedAsset) return response;
  await response.body?.cancel();
  return env.ASSETS.fetch(new Request(new URL('/index.html', url).href, init));
}

/** Response headers: the security header set, Server removed, cache and transform rules. */
function finish(response: Response, route: Route): Response {
  // Responses from fetch() and the assets binding have immutable headers: rewrap (the body stream
  // is passed on, not read).
  const out = new Response(response.body, response);
  const headers = out.headers;
  for (const name of REMOVED_RESPONSE_HEADERS) headers.delete(name);
  headers.delete(WAKE_HEADER);
  for (const [name, value] of Object.entries(ENFORCED_HEADERS)) headers.set(name, value);
  for (const [name, value] of Object.entries(DEFAULT_HEADERS)) {
    if (!headers.has(name)) headers.set(name, value);
  }

  if (route.kind === 'static') {
    // Hashed build assets are immutable; everything else (index.html) is revalidated so a new
    // release is picked up at once. A missing asset is not cached.
    headers.set('cache-control', route.hashedAsset && out.status < 400 ? CACHE_HASHED_ASSET : CACHE_REVALIDATE);
  } else if (route.kind === 'api' && route.stream !== 'default') {
    // PMTiles byte ranges and the SSE stream: Cloudflare must not compress or otherwise transform
    // them (Range offsets refer to the stored bytes; compression would buffer events). The server
    // sends no-transform on the stream already; add it to the PMTiles responses too.
    const cacheControl = headers.get('cache-control');
    if (!cacheControl) headers.set('cache-control', 'no-transform');
    else if (!/(^|,)\s*no-transform\s*(,|$)/i.test(cacheControl)) headers.set('cache-control', `${cacheControl}, no-transform`);
  }
  return out;
}
