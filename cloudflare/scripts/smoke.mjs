#!/usr/bin/env node
// Post-deploy smoke test of OpenPhotos on Cloudflare (docs/design/cloudflare-native.md section 5).
// Run by .github/workflows/deploy-cloudflare.yml after `wrangler deploy`; also by hand:
//
//   node scripts/smoke.mjs https://photos.example.com
//
// Always:
//   1. /api/health and /api/auth/health answer OK (waits while the containers are provisioned on a
//      first deploy)
//   2. the security headers of deploy/Caddyfile are on /, a hashed asset and /api/health
//   3. the worker container is healthy (/api/health/worker). It may be asleep because nothing is
//      due; after a deploy that counts only once the new worker has been up, so a worker that
//      cannot start fails here. The Cron Trigger must also be able to read the job queue.
//   Checks 1 and 3 also wait until the api, auth and worker containers run the version that was
//   deployed: the same version id at the edge and in each service (src/policy.ts), and
//   SMOKE_VERSION if it is set (the workflow sets it). Later checks then test the new version.
// With a test account (OPENPHOTOS_SMOKE_EMAIL and OPENPHOTOS_SMOKE_PASSWORD; a plain member
// account made for this, never the owner's):
//   4. an SSE stream (/api/events) stays open for SMOKE_SSE_SECONDS (180) with heartbeats.
//      That stream crosses Worker, Durable Object and container, and the api's LISTEN on
//      PlanetScale feeds it.
//   5. a file of SMOKE_UPLOAD_MIB (20, so several 8 MiB parts) is uploaded, downloaded byte for
//      byte, then moved to the trash and purged
//
// Exit code 0 when every check that ran passed. Requires Node 22.18 or later (it imports the header
// values from src/policy.ts, so they cannot drift from the Worker's).
import { createHash, randomBytes } from 'node:crypto';
import { setTimeout as sleep } from 'node:timers/promises';
import { DEFAULT_HEADERS, ENFORCED_HEADERS, SERVICE_VERSION_HEADER, VERSION_HEADER } from '../src/policy.ts';

const base = (process.argv[2] ?? process.env.OPENPHOTOS_SMOKE_URL ?? '').replace(/\/+$/, '');
if (!/^https:\/\/[^/]+$/.test(base)) {
  console.error('usage: node scripts/smoke.mjs https://<your domain>');
  process.exit(2);
}
const seconds = (name, fallback) => Number(process.env[name] ?? fallback);
const SSE_SECONDS = seconds('SMOKE_SSE_SECONDS', 180);
const WAIT_SECONDS = seconds('SMOKE_WAIT_SECONDS', 900);
const UPLOAD_MIB = seconds('SMOKE_UPLOAD_MIB', 20);
const VERSION = process.env.SMOKE_VERSION ?? '';
const EMAIL = process.env.OPENPHOTOS_SMOKE_EMAIL ?? '';
const PASSWORD = process.env.OPENPHOTOS_SMOKE_PASSWORD ?? '';
const CSRF = { 'x-openphotos-csrf': '1' };
const inActions = process.env.GITHUB_ACTIONS === 'true';

const failures = [];
const log = (message) => console.log(message);
function fail(check, message) {
  failures.push(`${check}: ${message}`);
  console.log(inActions ? `::error title=smoke ${check}::${message}` : `FAIL ${check}: ${message}`);
}
const pass = (check, message) => log(`ok   ${check}: ${message}`);

async function get(path, init = {}) {
  return fetch(base + path, { redirect: 'manual', signal: AbortSignal.timeout(30_000), ...init });
}

/** Polls until `test` returns a truthy value or the time runs out; returns the last value. */
async function waitFor(what, test, limitSeconds = WAIT_SECONDS) {
  const deadline = Date.now() + limitSeconds * 1000;
  let last;
  for (let attempt = 1; ; attempt++) {
    try {
      last = await test();
      if (last?.ok) return last;
    } catch (error) {
      last = { ok: false, detail: String(error) };
    }
    if (Date.now() > deadline) return last;
    if (attempt === 1 || attempt % 6 === 0) log(`     waiting for ${what}: ${last?.detail ?? ''}`);
    await sleep(10_000);
  }
}

/** Why a health response is not from the deployed version, or null when it is. */
function outdated(response) {
  const edge = response.headers.get(VERSION_HEADER);
  const service = response.headers.get(SERVICE_VERSION_HEADER);
  if (!edge) return `no ${VERSION_HEADER} header: the edge Worker is an older version`;
  if (VERSION && edge !== VERSION) return `the edge Worker is version ${edge}, deployed was ${VERSION}`;
  if (!service) return `no ${SERVICE_VERSION_HEADER} header: the container is not up, or an older version is`;
  if (service !== edge) return `the container still runs version ${service}, the edge is ${edge}`;
  return null;
}

// --- 1. API and auth health -----------------------------------------------------------------------
async function checkHealth(name, path) {
  const result = await waitFor(path, async () => {
    const response = await get(path);
    const body = await response.text();
    const answer = `${response.status} ${body.slice(0, 200)}`;
    if (response.status !== 200 || JSON.parse(body).status !== 'ok') return { ok: false, detail: answer };
    const old = outdated(response);
    return { ok: !old, detail: old ? `${answer}, but ${old}` : `${answer}, version ${response.headers.get(VERSION_HEADER)}` };
  });
  if (result.ok) pass(`${name} health`, result.detail);
  else fail(`${name} health`, `${path}: ${result.detail}`);
  return result.ok;
}

// --- 2. Security headers --------------------------------------------------------------------------
function compareHeaders(check, response) {
  let ok = true;
  for (const [name, value] of Object.entries(ENFORCED_HEADERS)) {
    if (response.headers.get(name) !== value) {
      ok = false;
      fail(check, `${name} is ${JSON.stringify(response.headers.get(name))}, expected ${JSON.stringify(value)}`);
    }
  }
  for (const [name, value] of Object.entries(DEFAULT_HEADERS)) {
    if (response.headers.get(name) !== value) {
      ok = false;
      fail(check, `${name} is ${JSON.stringify(response.headers.get(name))}, expected ${JSON.stringify(value)}`);
    }
  }
  if (response.headers.has('server') && response.headers.get('server') !== 'cloudflare') {
    // Cloudflare's edge adds `Server: cloudflare` itself; anything else leaked from upstream.
    ok = false;
    fail(check, `Server header ${JSON.stringify(response.headers.get('server'))} reaches the browser`);
  }
  return ok;
}

async function checkHeaders() {
  const index = await get('/');
  const html = await index.text();
  let ok = compareHeaders('headers /', index);
  if (index.headers.get('cache-control') !== 'no-cache') {
    ok = false;
    fail('headers /', `cache-control is ${index.headers.get('cache-control')}, expected no-cache`);
  }
  const asset = /src="(\/assets\/[^"]+\.js)"/.exec(html)?.[1];
  if (!asset) {
    ok = false;
    fail('headers asset', 'no /assets/*.js script in index.html');
  } else {
    const response = await get(asset);
    await response.arrayBuffer();
    ok = compareHeaders(`headers ${asset}`, response) && ok;
    if (response.headers.get('cache-control') !== 'public, max-age=31536000, immutable') {
      ok = false;
      fail('headers asset', `cache-control is ${response.headers.get('cache-control')}`);
    }
  }
  const health = await get('/api/health');
  await health.arrayBuffer();
  ok = compareHeaders('headers /api/health', health) && ok;
  const internal = await get('/api/internal/smoke');
  await internal.arrayBuffer();
  if (internal.status !== 404) {
    ok = false;
    fail('headers', `/api/internal/* answered ${internal.status}, expected 404`);
  }
  const http = await fetch(base.replace('https://', 'http://') + '/', { redirect: 'manual' });
  await http.arrayBuffer();
  if (![301, 308].includes(http.status) || !http.headers.get('location')?.startsWith('https://')) {
    ok = false;
    fail('headers', `http:// answered ${http.status}, expected a redirect to https://`);
  }
  if (ok) pass('security headers', `/, ${asset}, /api/health; /api/internal blocked; http redirects`);
}

// --- 3. Worker container --------------------------------------------------------------------------
async function checkWorker() {
  const result = await waitFor('the worker container (/api/health/worker)', async () => {
    const response = await get('/api/health/worker');
    const body = await response.text();
    const { status, state, lookout } = JSON.parse(body);
    const old = outdated(response);
    const detail = `${response.status} ${body}${old ? `, but ${old}` : ''}`;
    return { ok: response.status === 200 && status === 'ok' && lookout !== 'failing' && !old, state, lookout, detail };
  });
  if (result.ok) {
    pass('worker health', result.state === 'asleep' ? 'asleep, nothing to do; this version has been up and healthy' : `${result.state}, /healthz OK`);
  } else if (result.lookout === 'failing' && result.state !== 'down') {
    fail(
      'worker health',
      `${result.detail}. The worker runs, but the Cron Trigger cannot read the job queue in the database, so a sleeping worker would miss jobs. ` +
        'See "could not read the job queue" in the Worker logs; until it is solved, set the repository variable OPENPHOTOS_WORKER_SLEEP to off.',
    );
  } else {
    fail('worker health', `${result.detail}. The cron starts it within 2 minutes of a deploy; see the Worker logs.`);
  }
}

// --- 4 and 5: with a test account -------------------------------------------------------------------
async function signIn() {
  const response = await get('/api/auth/sign-in/email', {
    method: 'POST',
    headers: { 'content-type': 'application/json', origin: base },
    body: JSON.stringify({ email: EMAIL, password: PASSWORD }),
  });
  await response.arrayBuffer();
  const cookies = response.headers.getSetCookie().map((cookie) => cookie.split(';', 1)[0]);
  if (response.status !== 200 || cookies.length === 0) {
    fail('sign-in', `POST /api/auth/sign-in/email answered ${response.status}`);
    return null;
  }
  pass('sign-in', 'test account signed in');
  return cookies.join('; ');
}

async function checkEvents(cookie) {
  const started = Date.now();
  const controller = new AbortController();
  let response;
  try {
    response = await fetch(`${base}/api/events`, { headers: { cookie, accept: 'text/event-stream' }, signal: controller.signal });
  } catch (error) {
    fail('sse', `could not open /api/events: ${error}`);
    return;
  }
  if (response.status !== 200 || !response.headers.get('content-type')?.startsWith('text/event-stream')) {
    fail('sse', `/api/events answered ${response.status} ${response.headers.get('content-type')}`);
    controller.abort();
    return;
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let heartbeats = 0;
  let events = 0;
  let lastData = Date.now();
  let longestGap = 0;
  let buffer = '';
  const stop = setTimeout(() => controller.abort(), SSE_SECONDS * 1000);
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      const now = Date.now();
      longestGap = Math.max(longestGap, now - lastData);
      lastData = now;
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split('\n');
      buffer = lines.pop() ?? '';
      for (const line of lines) {
        if (line.startsWith(':')) heartbeats++;
        else if (line.startsWith('event:') || line.startsWith('data:')) events++;
      }
    }
  } catch (error) {
    if (!controller.signal.aborted) {
      fail('sse', `stream failed after ${Math.round((Date.now() - started) / 1000)} s: ${error}`);
      return;
    }
  } finally {
    clearTimeout(stop);
  }
  const held = Math.round((Date.now() - started) / 1000);
  if (held < SSE_SECONDS - 1) fail('sse', `stream closed after ${held} s (wanted ${SSE_SECONDS} s); the client falls back to polling, but check the limits`);
  else if (heartbeats === 0) fail('sse', `no heartbeat in ${held} s`);
  else if (longestGap > 60_000) fail('sse', `${Math.round(longestGap / 1000)} s without a byte: something buffers the stream`);
  else pass('sse', `open ${held} s, ${heartbeats} heartbeats, ${events} event lines, longest gap ${Math.round(longestGap / 1000)} s`);
}

/** A valid 1x1 JPEG followed by random bytes: unique each run, decodable by the worker. */
function testFile(size) {
  const jpeg = Buffer.from(
    '/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAAMCAgICAgMCAgIDAwMDBAYEBAQEBAgGBgUGCQgKCgkICQkKDA8MCgsOCwkJDRENDg8QEBEQCgwSExIQEw8QEBD/yQALCAABAAEBAREA/8wABgAQEAX/2gAIAQEAAD8A0s8g/9k=',
    'base64',
  );
  return Buffer.concat([jpeg, randomBytes(Math.max(0, size - jpeg.length))]);
}

async function api(cookie, method, path, body) {
  const response = await get(path, {
    method,
    headers: { cookie, ...CSRF, ...(body === undefined ? {} : { 'content-type': 'application/json' }) },
    body: body === undefined ? undefined : JSON.stringify(body),
    signal: AbortSignal.timeout(120_000),
  });
  const text = await response.text();
  let json = null;
  try {
    json = text ? JSON.parse(text) : null;
  } catch {
    // not JSON
  }
  return { status: response.status, json, text };
}

async function checkUpload(cookie) {
  const bytes = testFile(UPLOAD_MIB * 1024 * 1024);
  const sha256 = createHash('sha256').update(bytes).digest('hex');
  const created = await api(cookie, 'POST', '/api/uploads', {
    fileName: `openphotos-smoke-${Date.now()}.jpg`,
    size: bytes.length,
    mime: 'image/jpeg',
    sha256,
    lastModified: Date.now(),
  });
  if (created.status >= 300 || !created.json?.upload) {
    fail('upload', `create answered ${created.status} ${created.text.slice(0, 300)}`);
    return;
  }
  const upload = created.json.upload;
  const partSize = Number(upload.partSize);
  const started = Date.now();
  for (let part = 1, offset = 0; offset < bytes.length; part++, offset += partSize) {
    const chunk = bytes.subarray(offset, Math.min(offset + partSize, bytes.length));
    const response = await get(`/api/uploads/${upload.id}/parts/${part}`, {
      method: 'PUT',
      headers: { cookie, ...CSRF, 'content-type': 'application/octet-stream' },
      body: chunk,
      signal: AbortSignal.timeout(300_000),
    });
    const text = await response.text();
    if (response.status !== 200) {
      fail('upload', `part ${part} answered ${response.status} ${text.slice(0, 300)}`);
      await api(cookie, 'DELETE', `/api/uploads/${upload.id}`);
      return;
    }
  }
  let done = await api(cookie, 'POST', `/api/uploads/${upload.id}/complete`);
  let assetId = done.json?.assetId ?? null;
  for (let i = 0; !assetId && done.status < 300 && i < 60; i++) {
    await sleep(5_000);
    done = await api(cookie, 'GET', `/api/uploads/${upload.id}`);
    assetId = done.json?.assetId ?? null;
  }
  if (!assetId) {
    fail('upload', `no asset after completion: ${done.status} ${done.text.slice(0, 300)}`);
    return;
  }
  const uploadSeconds = (Date.now() - started) / 1000;

  try {
    const response = await get(`/api/assets/${assetId}/original`, { headers: { cookie }, signal: AbortSignal.timeout(300_000) });
    const downloaded = Buffer.from(await response.arrayBuffer());
    const same = response.status === 200 && createHash('sha256').update(downloaded).digest('hex') === sha256;
    if (same) {
      pass('upload', `${UPLOAD_MIB} MiB in ${Math.ceil(bytes.length / partSize)} parts (${uploadSeconds.toFixed(1)} s), downloaded byte for byte`);
    } else {
      fail('upload', `download answered ${response.status}, ${downloaded.length} bytes, content differs`);
    }
  } finally {
    const trashed = await api(cookie, 'POST', '/api/assets/trash', { assetIds: [assetId] });
    const purged = await api(cookie, 'POST', '/api/trash/purge', { assetIds: [assetId] });
    if (trashed.status >= 300 || purged.status >= 300) {
      fail('cleanup', `trash ${trashed.status}, purge ${purged.status}: delete ${assetId} by hand`);
    } else {
      pass('cleanup', 'test file trashed and purged');
    }
  }
}

log(`Smoke test of ${base}`);
const authHealthy = await checkHealth('auth', '/api/auth/health');
const healthy = (await checkHealth('api', '/api/health')) && authHealthy;
await checkHeaders();
await checkWorker();
if (!healthy) {
  log('     skipping the signed-in checks: the api or auth service is not healthy');
} else if (!EMAIL || !PASSWORD) {
  const note = 'OPENPHOTOS_SMOKE_EMAIL / OPENPHOTOS_SMOKE_PASSWORD not set: SSE and upload checks skipped';
  log(inActions ? `::notice title=smoke::${note}` : `skip ${note}`);
} else {
  const cookie = await signIn();
  if (cookie) {
    await checkEvents(cookie);
    await checkUpload(cookie);
  }
}
if (failures.length > 0) {
  log(`\n${failures.length} check(s) failed.`);
  process.exit(1);
}
log('\nAll checks passed.');
