// The look at the job queue from inside the Workers runtime, over a real socket. With a database
// (CI: OPENPHOTOS_TEST_DATABASE_URL) it reads a minimal `jobs` table; that the same SQL fits the
// real table is checked by server/tests/jobs/test_sleep.py.
import { Client } from 'pg';
import { beforeAll, describe, expect, it } from 'vitest';
import { connectionConfig, workIsDue } from '../src/lookout';
import { testEnv } from './helpers';

const { TEST_DATABASE_URL: url, REQUIRE_DB: required } = testEnv as unknown as { TEST_DATABASE_URL: string; REQUIRE_DB: string };

describe('the connection', () => {
  it('uses the URL the containers get, with a verified certificate unless TLS is switched off', () => {
    const config = connectionConfig('postgresql+psycopg://user:p%40ss@db.example.com:5432/photos?sslmode=verify-full&sslrootcert=system');
    expect(config).toMatchObject({ connectionString: 'postgresql://user:p%40ss@db.example.com:5432/photos', ssl: true });
    expect(connectionConfig('postgresql://u:p@db.example.com/photos').ssl).toBe(true);
    expect(connectionConfig('postgresql://u:p@localhost/photos?sslmode=disable').ssl).toBe(false);
  });

  it('fails cleanly when nobody answers', async () => {
    await expect(workIsDue('postgresql://u:p@127.0.0.1:1/photos?sslmode=disable')).rejects.toThrow();
    await expect(workIsDue('')).rejects.toThrow();
  });
});

it('has a database in CI', () => {
  if (required) expect(url).toBeTruthy();
});

describe.skipIf(!url)('the queue', () => {
  const sql = async (...statements: string[]) => {
    const client = new Client(connectionConfig(url));
    client.on('error', () => {}); // the pending read fails when the socket closes, as in src/lookout.ts
    await client.connect();
    for (const statement of statements) await client.query(statement);
    await client.end();
  };
  const jobs = (...values: string[]) =>
    sql('TRUNCATE jobs', ...values.map((row) => `INSERT INTO jobs (stage, status, run_after, lease_expires_at) VALUES (${row})`));

  beforeAll(() =>
    sql('DROP TABLE IF EXISTS jobs', 'CREATE TABLE jobs (stage text, status text, run_after timestamptz, lease_expires_at timestamptz)'),
  );

  it('is empty, or holds only finished and later jobs: nothing is due', async () => {
    await jobs();
    expect(await workIsDue(url)).toBe(false);
    await jobs(
      `'thumb', 'succeeded', now() - interval '1 day', NULL`,
      `'thumb', 'dead', now() - interval '1 day', NULL`,
      `'thumb', 'queued', now() + interval '2 minutes', NULL`, // a delayed retry
      `'thumb', 'running', now() - interval '1 minute', now() + interval '1 minute'`,
    );
    expect(await workIsDue(url)).toBe(false);
  });

  it('holds a job that is due, or one whose worker is gone', async () => {
    await jobs(`'thumb', 'queued', now() - interval '1 second', NULL`);
    expect(await workIsDue(url)).toBe(true);
    await jobs(`'thumb', 'running', now() - interval '1 hour', now() - interval '1 second'`);
    expect(await workIsDue(url)).toBe(true);
  });

  it('is read for the stages of this worker, and housekeeping may wait', async () => {
    const lookup = { stages: ['thumb', 'upload-cleanup'], patientStages: ['upload-cleanup'], patienceSeconds: 3600 };
    await jobs(`'from-the-future', 'queued', now() - interval '1 day', NULL`, `'upload-cleanup', 'queued', now() - interval '50 minutes', NULL`);
    expect(await workIsDue(url, lookup)).toBe(false);
    await jobs(`'upload-cleanup', 'queued', now() - interval '61 minutes', NULL`);
    expect(await workIsDue(url, lookup)).toBe(true);
  });
});
