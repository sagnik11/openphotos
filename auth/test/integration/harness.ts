// Postgres-backed test harness. The database must already be at the Alembic head
// (`uv run alembic upgrade head` in server/); CI does that before running these tests.
//
// Like the server's tests: skipped when OPENPHOTOS_TEST_DATABASE_URL is not set, and a failure
// when OPENPHOTOS_REQUIRE_DB is set (CI), so they cannot be skipped silently there.
import pg from 'pg';
import { describe } from 'vitest';
import { checkSchema, createAuth, type Auth } from '../../src/auth.ts';
import type { ConnectDeps } from '../../src/connect.ts';
import { createPool } from '../../src/db.ts';
import { PASSWORD, SETUP_TOKEN, send, testConfig, type Handler, type Reply, type RequestOptions } from '../helpers.ts';
import { createHandler } from '../../src/server.ts';
import type { Config } from '../../src/config.ts';

export const DATABASE_URL = process.env.OPENPHOTOS_TEST_DATABASE_URL ?? '';

if (!DATABASE_URL && process.env.OPENPHOTOS_REQUIRE_DB) {
  throw new Error('OPENPHOTOS_REQUIRE_DB is set but OPENPHOTOS_TEST_DATABASE_URL is not');
}

/** `describe` that skips without a database. */
export const describeDb = DATABASE_URL ? describe : describe.skip;

const TABLES = [
  'oauth_clients',
  'oauth_resources',
  'jwks',
  'audit_log', 'invites', 'passkeys', 'rate_limits', 'verifications', 'sessions', 'accounts', 'libraries', 'users',
];

export interface DbHarness {
  pool: pg.Pool;
  auth: Auth;
  handler: Handler;
  config: Config;
  send(method: string, path: string, options?: RequestOptions): Promise<Reply>;
  /** Runs first-run setup; returns the owner's id and session cookie. */
  setup(email?: string): Promise<{ id: string; cookie: string }>;
  signIn(email: string, password?: string): Promise<Reply>;
  /** Creates a user through an invite from `inviterCookie`; returns id and session cookie. */
  invite(inviterCookie: string, role: string, email: string): Promise<{ id: string; cookie: string }>;
  audits(action?: string): Promise<{ action: string; actor_id: string | null; target: string | null; detail: Record<string, unknown> | null }[]>;
  close(): Promise<void>;
}

export async function dbHarness(env: Record<string, string> = {}, fetchClient?: ConnectDeps['fetchClient']): Promise<DbHarness> {
  const config = testConfig({ OPENPHOTOS_DATABASE_URL: DATABASE_URL, OPENPHOTOS_RATE_LIMIT_ENABLED: 'false', ...env });
  const pool = createPool(config.databaseUrl, 20);
  // TRUNCATE does not fire the row-level last-owner trigger.
  await pool.query(`TRUNCATE ${TABLES.join(', ')} CASCADE`);
  const auth = createAuth({ config, pool, setupToken: config.setupToken ?? SETUP_TOKEN, fetchClient });
  // Better Auth compares the tables and columns it needs with the database (read-only).
  await checkSchema(auth);
  const handler = createHandler(auth);
  const call = (method: string, path: string, options: RequestOptions = {}) => send(handler, method, path, options, config);
  const harness: DbHarness = {
    pool,
    auth,
    handler,
    config,
    send: call,
    async setup(email = 'owner@example.test') {
      const reply = await call('POST', '/setup', { body: { setupToken: SETUP_TOKEN, email, name: 'Olive Owner', password: PASSWORD } });
      if (reply.status !== 201) throw new Error(`setup failed: ${reply.status} ${JSON.stringify(reply.body)}`);
      return { id: reply.body.user.id, cookie: reply.sessionCookie! };
    },
    signIn(email, password = PASSWORD) {
      return call('POST', '/sign-in/email', { body: { email, password } });
    },
    async invite(inviterCookie, role, email) {
      const created = await call('POST', '/invite/create', { cookie: inviterCookie, body: { role } });
      if (created.status !== 201) throw new Error(`invite failed: ${created.status} ${JSON.stringify(created.body)}`);
      const accepted = await call('POST', '/invite/accept', {
        body: { token: created.body.token, email, name: 'Invited Person', password: PASSWORD, acknowledgeOperatorAccess: true },
      });
      if (accepted.status !== 201) throw new Error(`accept failed: ${accepted.status} ${JSON.stringify(accepted.body)}`);
      return { id: accepted.body.user.id, cookie: accepted.sessionCookie! };
    },
    async audits(action) {
      const result = await pool.query(
        `SELECT action, actor_id::text, target, detail FROM audit_log ${action ? 'WHERE action = $1' : ''} ORDER BY at, id`,
        action ? [action] : [],
      );
      return result.rows;
    },
    async close() {
      await pool.end();
    },
  };
  return harness;
}
