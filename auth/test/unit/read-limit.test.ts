import { describe, expect, it } from 'vitest';
import { createCounter } from '../../src/read-limit.ts';
import { memoryHarness, send } from '../helpers.ts';

describe('createCounter', () => {
  it('lets so many through in a minute, per key, and says how long to wait', () => {
    let at = 0;
    const count = createCounter({ windowMs: 60_000, max: 2, now: () => at });
    expect([count('a'), count('a')]).toEqual([null, null]);
    at = 15_000;
    expect(count('a')).toBe(45);
    expect(count('b')).toBeNull();
    at = 60_000;
    expect(count('a')).toBeNull();
  });

  it('forgets keys whose minute is over, then the oldest, so its memory is bounded', () => {
    let at = 0;
    const count = createCounter({ windowMs: 10, max: 1, maxKeys: 2, now: () => at });
    count('a');
    at = 5;
    count('b');
    at = 12; // the time of a is over
    count('c');
    expect(count('b')).not.toBeNull(); // still counted
    count('d'); // no room: the oldest, b, goes
    expect(count('d')).not.toBeNull();
    expect(count('b')).toBeNull();
  });
});

describe('the routes every start asks for', () => {
  it('are limited per client address and route', async () => {
    const h = await memoryHarness();
    const ask = async (path: string, ip: string) => (await send(h.handler, 'GET', path, { ip })).status;
    for (let i = 0; i < 100; i++) expect(await ask('/setup/status', '198.51.100.1')).toBe(200);
    expect(await ask('/setup/status', '198.51.100.1')).toBe(429);
    expect(await ask('/setup/status', '198.51.100.2')).toBe(200);
    expect(await ask('/get-session', '198.51.100.1')).toBe(200);
    expect(h.db.rate_limits).toEqual([]);
  });

  it('are not limited when rate limiting is off', async () => {
    const h = await memoryHarness({ OPENPHOTOS_RATE_LIMIT_ENABLED: 'false' });
    for (let i = 0; i < 101; i++) expect((await send(h.handler, 'GET', '/get-session')).status).toBe(200);
  });
});
