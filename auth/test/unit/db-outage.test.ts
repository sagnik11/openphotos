// The auth service while Postgres is down or restarting: no crash, 503 with a JSON error, health
// says unhealthy, and startup waits for the database. No Postgres needed: the "database" is a
// closed port or a stand-in.
import { EventEmitter } from 'node:events';
import type { AddressInfo } from 'node:net';
import { describe, expect, it, vi } from 'vitest';
import { createAuth, type Auth } from '../../src/auth.ts';
import {
  backoffDelay,
  createPool,
  isDatabaseUnavailable,
  pingDatabase,
  waitForDatabase,
  watchPool,
} from '../../src/db.ts';
import { cachedDatabaseCheck, createHandler, createHttpServer } from '../../src/server.ts';
import { SETUP_TOKEN, request, testConfig } from '../helpers.ts';

// Nothing listens on port 1: connecting is refused at once.
const DEAD_URL = 'postgresql://openphotos:x@127.0.0.1:1/openphotos';

function refused(): Error {
  return Object.assign(new Error('connect ECONNREFUSED 127.0.0.1:5432'), { code: 'ECONNREFUSED' });
}

describe('isDatabaseUnavailable', () => {
  it('recognises lost connections and a database that is starting or stopping', () => {
    expect(isDatabaseUnavailable(refused())).toBe(true);
    expect(isDatabaseUnavailable(Object.assign(new Error('x'), { code: 'ECONNRESET' }))).toBe(true);
    expect(isDatabaseUnavailable(Object.assign(new Error('terminating connection'), { code: '57P01' }))).toBe(true);
    expect(isDatabaseUnavailable(Object.assign(new Error('starting up'), { code: '57P03' }))).toBe(true);
    expect(isDatabaseUnavailable(Object.assign(new Error('x'), { code: '08006' }))).toBe(true);
    expect(isDatabaseUnavailable(new Error('Connection terminated unexpectedly'))).toBe(true);
    expect(isDatabaseUnavailable(new Error('timeout exceeded when trying to connect'))).toBe(true);
    expect(isDatabaseUnavailable(new Error('wrapper', { cause: refused() }))).toBe(true);
    expect(isDatabaseUnavailable(new AggregateError([refused(), refused()]))).toBe(true);
  });

  it('does not mistake bugs or bad input for an outage', () => {
    expect(isDatabaseUnavailable(new Error('boom'))).toBe(false);
    expect(isDatabaseUnavailable(Object.assign(new Error('duplicate key'), { code: '23505' }))).toBe(false);
    expect(isDatabaseUnavailable(Object.assign(new Error('syntax error'), { code: '42601' }))).toBe(false);
    expect(isDatabaseUnavailable('ECONNREFUSED')).toBe(false);
    expect(isDatabaseUnavailable(null)).toBe(false);
  });
});

describe('the pool', () => {
  it('survives an idle connection failing', async () => {
    const pool = createPool(DEAD_URL);
    // Without a listener, emitting 'error' throws, which is what killed the process.
    expect(() => pool.emit('error', new Error('terminating connection due to administrator command'))).not.toThrow();
    await pool.end();
  });

  it('survives a connection failing while a request holds it', async () => {
    const pool = new EventEmitter();
    watchPool(pool as never);
    const client = new EventEmitter();
    pool.emit('connect', client);
    expect(() => client.emit('error', new Error('Connection terminated unexpectedly'))).not.toThrow();
  });

  it('fails a query with a recognisable error while the database is down', async () => {
    const pool = createPool(DEAD_URL);
    const error = await pool.query('SELECT 1').then(
      () => null,
      (e: unknown) => e,
    );
    expect(error).not.toBeNull();
    expect(isDatabaseUnavailable(error)).toBe(true);
    expect(await pingDatabase(pool)).toBe(false);
    await pool.end();
  });
});

describe('requests while the database is down', () => {
  it('answer 503 with a JSON error when the handler throws a connection error', async () => {
    const auth = { handler: async () => Promise.reject(refused()) } as unknown as Auth;
    const handler = createHandler(auth);
    const response = await handler(request('GET', '/get-session'));
    expect(response.status).toBe(503);
    expect(response.headers.get('content-type')).toContain('application/json');
    expect(response.headers.get('retry-after')).toBe('5');
    expect(await response.json()).toMatchObject({ code: 'DATABASE_UNAVAILABLE' });
  });

  it('answer 503 when Better Auth turns the failed query into its own 500', async () => {
    const auth = { handler: async () => new Response('{"message":"Internal Server Error"}', { status: 500 }) } as unknown as Auth;
    const down = { query: async () => Promise.reject(refused()) };
    const response = await createHandler(auth, undefined, down)(request('GET', '/get-session'));
    expect(response.status).toBe(503);
    expect(await response.json()).toMatchObject({ code: 'DATABASE_UNAVAILABLE' });
  });

  it('leave a 500 alone when the database is fine', async () => {
    const auth = { handler: async () => new Response('{"message":"Internal Server Error"}', { status: 500 }) } as unknown as Auth;
    const up = { query: async () => ({ rows: [] }) };
    const response = await createHandler(auth, undefined, up)(request('GET', '/get-session'));
    expect(response.status).toBe(500);
  });

  it('turn an unexpected error into a JSON 500 instead of a rejection', async () => {
    const auth = { handler: async () => Promise.reject(new Error('bug')) } as unknown as Auth;
    const response = await createHandler(auth)(request('GET', '/get-session'));
    expect(response.status).toBe(500);
    expect(await response.json()).toMatchObject({ code: 'INTERNAL_ERROR' });
  });

  it('answer 503 end to end: real Better Auth, a pool whose queries all fail', async () => {
    const pool = createPool(DEAD_URL);
    const auth = createAuth({ config: testConfig(), pool, setupToken: SETUP_TOKEN });
    const handler = createHandler(auth, undefined, pool);
    const session = await handler(request('GET', '/get-session'));
    expect(session.status).toBe(503);
    const signIn = await handler(request('POST', '/sign-in/email', { body: { email: 'a@example.test', password: 'whatever-long-password-1' } }));
    expect(signIn.status).toBe(503);
    expect(await signIn.json()).toMatchObject({ code: 'DATABASE_UNAVAILABLE' });
    await pool.end();
  });
});

describe('health', () => {
  async function health(up: boolean) {
    const auth = { handler: async () => new Response('{}') } as unknown as Auth;
    const server = createHttpServer(testConfig(), createHandler(auth), { databaseUp: async () => up });
    await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
    try {
      const { port } = server.address() as AddressInfo;
      const response = await fetch(`http://127.0.0.1:${port}/api/auth/health`);
      return { status: response.status, body: await response.json() };
    } finally {
      server.close();
    }
  }

  it('is ok while the database answers', async () => {
    expect(await health(true)).toEqual({ status: 200, body: { status: 'ok' } });
  });

  it('is unhealthy while the database is unreachable', async () => {
    expect(await health(false)).toEqual({ status: 503, body: { status: 'unhealthy', database: 'unreachable' } });
  });

  it('answers 503 for the real pool against a closed port', async () => {
    const pool = createPool(DEAD_URL);
    const auth = { handler: async () => new Response('{}') } as unknown as Auth;
    const server = createHttpServer(testConfig(), createHandler(auth), { databaseUp: cachedDatabaseCheck(() => pingDatabase(pool)) });
    await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
    try {
      const { port } = server.address() as AddressInfo;
      const response = await fetch(`http://127.0.0.1:${port}/api/auth/health`);
      expect(response.status).toBe(503);
    } finally {
      server.close();
      await pool.end();
    }
  });
});

describe('cachedDatabaseCheck', () => {
  it('asks once at a time and remembers the answer briefly', async () => {
    const check = vi.fn<() => Promise<boolean>>(async () => true);
    const cached = cachedDatabaseCheck(check, 60_000);
    expect(await Promise.all([cached(), cached(), cached()])).toEqual([true, true, true]);
    expect(await cached()).toBe(true);
    expect(check).toHaveBeenCalledTimes(1);
  });

  it('treats a check that throws as down', async () => {
    const cached = cachedDatabaseCheck(async () => Promise.reject(new Error('x')), 0);
    expect(await cached()).toBe(false);
  });
});

describe('startup', () => {
  it('backs off with growing delays', () => {
    const delays = [1, 2, 3, 4, 5, 6, 7, 8].map((attempt) => backoffDelay(attempt, 100, 1_000));
    expect(delays[0]).toBeGreaterThanOrEqual(75);
    expect(delays[0]).toBeLessThanOrEqual(125);
    expect(Math.max(...delays)).toBeLessThanOrEqual(1_250);
    expect(delays[7]!).toBeGreaterThanOrEqual(750);
  });

  it('waits for the database instead of giving up', async () => {
    let calls = 0;
    const flaky = {
      query: async () => {
        calls += 1;
        if (calls <= 3) throw refused();
        return { rows: [] };
      },
    };
    const waited: number[] = [];
    const ok = await waitForDatabase(flaky, { sleep: async (ms) => void waited.push(ms), baseMs: 100 });
    expect(ok).toBe(true);
    expect(calls).toBe(4);
    expect(waited).toHaveLength(3);
    expect(waited[2]!).toBeGreaterThan(waited[0]!);
  });

  it('stops waiting at shutdown', async () => {
    let stop = false;
    const down = { query: async () => Promise.reject(refused()) };
    const ok = await waitForDatabase(down, {
      stopped: () => stop,
      sleep: async () => {
        stop = true;
      },
    });
    expect(ok).toBe(false);
  });
});
