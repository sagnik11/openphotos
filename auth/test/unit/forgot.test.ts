// "Forgot password?" without a database: the route, its limits and how long it takes. What it writes
// is in test/integration/forgot.test.ts.
import { describe, expect, it } from 'vitest';
import { FORGOT_SECONDS, evenly } from '../../src/forgot.ts';
import { memoryHarness, send, testConfig, type RequestOptions } from '../helpers.ts';

const WAKE = 'x-openphotos-wake-worker';
const body = { email: 'olive@example.test' };

describe('POST /forgot-password', () => {
  it('needs mail to be on, and says so whatever the address is', async () => {
    const h = await memoryHarness();
    const user = await h.addUser();
    for (const email of [user.email, 'nobody@example.test']) {
      const reply = await send(h.handler, 'POST', '/forgot-password', { body: { email } });
      expect([reply.status, reply.body.code]).toEqual([409, 'MAIL_OFF']);
    }
    expect((await send(h.handler, 'GET', '/setup/status')).body.mail).toBe(false);
  });

  it('answers with nothing but yes, and wakes the worker only where it sleeps', async () => {
    const awake = await memoryHarness({ OPENPHOTOS_MAIL: 'on' });
    const reply = await send(awake.handler, 'POST', '/forgot-password', { body });
    expect([reply.status, reply.body]).toEqual([200, { status: true }]);
    expect(reply.headers.has(WAKE)).toBe(false);
    expect(reply.setCookies).toEqual([]);
    const sleeps = await memoryHarness({ OPENPHOTOS_MAIL: 'on', OPENPHOTOS_WORKER_SLEEP: 'on' });
    expect((await send(sleeps.handler, 'POST', '/forgot-password', { body })).headers.get(WAKE)).toBe('1');
  });

  it('has the same guards as the other public routes', async () => {
    const h = await memoryHarness({ OPENPHOTOS_MAIL: 'on' });
    const refused = async (options: RequestOptions) => (await send(h.handler, 'POST', '/forgot-password', { body, ...options })).status;
    expect(await refused({ csrf: false })).toBe(403);
    // Better Auth compares the origin when the browser sends a cookie along; without one there is nothing to abuse.
    expect(await refused({ origin: 'https://evil.example', cookie: '__Host-openphotos.session_token=x' })).toBe(403);
    expect(await refused({ headers: { 'sec-fetch-site': 'cross-site' } })).toBe(403);
    expect(await refused({ body: { email: 'not an address' } })).toBe(400);
    expect(await refused({ body: {} })).toBe(400);
    expect((await send(h.handler, 'GET', '/forgot-password')).status).toBe(405);
  });

  it('takes ten an hour from one client address, whatever is typed in', async () => {
    const h = await memoryHarness({ OPENPHOTOS_MAIL: 'on' });
    const ask = (i: number, ip = '198.51.100.7') => send(h.handler, 'POST', '/forgot-password', { body: { email: `somebody${i}@example.test` }, ip });
    for (let i = 0; i < 10; i++) expect((await ask(i)).status).toBe(200);
    const refused = await ask(10);
    expect(refused.status).toBe(429);
    expect(Number(refused.headers.get('x-retry-after'))).toBeGreaterThan(60);
    expect((await ask(11, '198.51.100.8')).status).toBe(200);
  });

  it('keeps the counters of accounts from being tidied away before their time', async () => {
    // Better Auth deletes rows of rate_limits that are older than the longest window of its rules.
    const h = await memoryHarness({ OPENPHOTOS_MAIL: 'on' });
    const plugins = (await h.auth.$context).options.plugins ?? [];
    const windows = plugins.flatMap((plugin) => ('rateLimit' in plugin ? (plugin.rateLimit ?? []) : [])).map((rule) => rule.window);
    expect(Math.max(...windows)).toBeGreaterThanOrEqual(FORGOT_SECONDS);
  });
});

describe('evenly', () => {
  it.each([
    [3, 997],
    [235, 765],
    [999, 1],
    [1000, 0],
    [1200, 800],
  ])('%d ms of work waits %d ms more', async (worked, wait) => {
    const startedAt = performance.now();
    await evenly(0, () => worked);
    const waited = performance.now() - startedAt;
    expect(waited).toBeGreaterThanOrEqual(wait - 2);
    expect(waited).toBeLessThan(wait + 250);
  });
});

describe('the mail setting', () => {
  it('is off unless it is on, and nothing else about mail is read', () => {
    expect(testConfig()).toMatchObject({ mail: false, workerSleeps: false });
    expect(testConfig({ OPENPHOTOS_MAIL: '' }).mail).toBe(false); // as compose.yml passes it
    expect(testConfig({ OPENPHOTOS_MAIL: 'on', OPENPHOTOS_WORKER_SLEEP: 'on' })).toMatchObject({ mail: true, workerSleeps: true });
    const config = testConfig({ OPENPHOTOS_SMTP_HOST: 'smtp.example.test', OPENPHOTOS_SMTP_PASSWORD: 'a-password' });
    expect(config.mail).toBe(false);
    expect(JSON.stringify(config)).not.toContain('a-password');
  });
});
