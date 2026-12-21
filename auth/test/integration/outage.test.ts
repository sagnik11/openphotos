// A real Postgres whose connections are cut: pooled connections die (idle and in use), the
// process does not, and requests work again once new connections succeed.
import { afterAll, beforeAll, expect, it } from 'vitest';
import { isDatabaseUnavailable } from '../../src/db.ts';
import { dbHarness, describeDb, type DbHarness } from './harness.ts';

let h: DbHarness;

beforeAll(async () => {
  h = await dbHarness();
});

afterAll(async () => {
  await h.close();
});

/** Terminates every other connection to the database, as a restart of the server would. */
async function cutConnections(): Promise<void> {
  const admin = new (await import('pg')).default.Client({ connectionString: process.env.OPENPHOTOS_TEST_DATABASE_URL!.replace(/^postgres(ql)?\+[a-z0-9_]+:\/\//i, 'postgresql://') });
  await admin.connect();
  try {
    await admin.query('SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = current_database() AND pid <> pg_backend_pid()');
  } finally {
    await admin.end();
  }
}

describeDb('a database whose connections are cut', () => {
  it('does not crash on idle connections that are terminated, and recovers', async () => {
    const errors: unknown[] = [];
    process.on('uncaughtException', (error) => errors.push(error));
    const before = await h.pool.connect();
    const second = await h.pool.connect();
    before.release();
    second.release(); // two idle connections
    await cutConnections();
    await new Promise((resolve) => setTimeout(resolve, 300));
    // The first query may meet a dead connection; the pool then opens a new one.
    const results = await Promise.allSettled([h.pool.query('SELECT 1'), h.pool.query('SELECT 1')]);
    const failures = results.flatMap((result) => (result.status === 'rejected' ? [result.reason] : []));
    expect(failures.every((reason) => isDatabaseUnavailable(reason))).toBe(true);
    expect((await h.pool.query('SELECT 1 AS one')).rows[0].one).toBe(1);
    expect(errors).toEqual([]);
  });

  it('does not crash when the connection dies while a request holds it, and recovers', async () => {
    const errors: unknown[] = [];
    process.on('uncaughtException', (error) => errors.push(error));
    const client = await h.pool.connect();
    await cutConnections();
    await new Promise((resolve) => setTimeout(resolve, 300));
    const failure = await client.query('SELECT 1').then(
      () => null,
      (error: unknown) => error,
    );
    expect(isDatabaseUnavailable(failure)).toBe(true);
    client.release(true); // discard the broken client
    expect((await h.pool.query('SELECT 1 AS one')).rows[0].one).toBe(1);
    expect(errors).toEqual([]);
    const status = await h.send('GET', '/setup/status');
    expect(status.status).toBe(200);
  });
});
