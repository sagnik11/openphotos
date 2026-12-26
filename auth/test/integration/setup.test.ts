import { afterEach, beforeEach, expect, it } from 'vitest';
import { checkSchema, createAuth, isSchemaMismatch } from '../../src/auth.ts';
import { createPool } from '../../src/db.ts';
import { PASSWORD, SECRET, SETUP_TOKEN, unsignLikeFastApi } from '../helpers.ts';
import { dbHarness, describeDb, type DbHarness } from './harness.ts';

describeDb('first-run setup', () => {
  let h: DbHarness;
  beforeEach(async () => {
    h = await dbHarness();
  });
  afterEach(async () => {
    await h.close();
  });

  const body = (extra: Record<string, unknown> = {}) => ({ setupToken: SETUP_TOKEN, email: 'Owner@Example.test', name: 'Olive Owner', password: PASSWORD, ...extra });

  it('Better Auth accepts the schema Alembic created', async () => {
    const context = await h.auth.$context;
    expect(context.checkSchema).toBeTypeOf('function');
    await expect(checkSchema(h.auth)).resolves.toBeUndefined();
  });

  it('Better Auth refuses a schema that is missing a column, and never repairs it', async () => {
    await h.pool.query('ALTER TABLE sessions RENAME COLUMN user_agent TO user_agent_renamed');
    const pool = createPool(h.config.databaseUrl, 2);
    try {
      const other = createAuth({ config: h.config, pool, setupToken: SETUP_TOKEN });
      const error = await checkSchema(other).then(
        () => null,
        (caught: unknown) => caught,
      );
      expect(isSchemaMismatch(error)).toBe(true);
      expect(String(error)).toContain('user_agent');
      const columns = await h.pool.query("SELECT column_name FROM information_schema.columns WHERE table_name = 'sessions' AND column_name = 'user_agent'");
      expect(columns.rowCount).toBe(0);
    } finally {
      await pool.end();
      await h.pool.query('ALTER TABLE sessions RENAME COLUMN user_agent_renamed TO user_agent');
    }
  });

  it('is open until the owner exists', async () => {
    expect((await h.send('GET', '/setup/status')).body).toEqual({ needsSetup: true, setupTokenRequired: true, mail: false });
    await h.setup();
    expect((await h.send('GET', '/setup/status')).body).toEqual({ needsSetup: false, setupTokenRequired: true, mail: false });
  });

  it('creates the owner and a credential account in one go, and signs in', async () => {
    const reply = await h.send('POST', '/setup', { body: body() });
    expect(reply.status).toBe(201);
    expect(reply.body.user).toMatchObject({ email: 'owner@example.test', name: 'Olive Owner', role: 'owner' });
    const userId = reply.body.user.id;
    // No library: the server creates it, with its key, on the owner's first request.
    expect((await h.pool.query('SELECT count(*)::int AS n FROM libraries')).rows[0].n).toBe(0);
    const account = await h.pool.query("SELECT account_id, password FROM accounts WHERE provider_id = 'credential'");
    expect(account.rows[0].account_id).toBe(userId);
    expect(account.rows[0].password).toMatch(/^\$argon2id\$v=19\$m=19456,t=2,p=1\$/);

    // The session cookie is a Better Auth session that FastAPI can validate.
    const token = unsignLikeFastApi(reply.sessionCookie!.split('=')[1]!, SECRET);
    const session = await h.pool.query('SELECT user_id::text FROM sessions WHERE token = $1', [token]);
    expect(session.rows).toEqual([{ user_id: userId }]);
    expect((await h.send('GET', '/get-session', { cookie: reply.sessionCookie })).body.user.id).toBe(userId);

    const actions = (await h.audits()).map((a) => a.action).sort();
    expect(actions).toEqual(['auth.login.success', 'setup.complete']);
    expect((await h.signIn('owner@example.test')).status).toBe(200);
  });

  it('refuses a wrong setup token, and audits it', async () => {
    const reply = await h.send('POST', '/setup', { body: body({ setupToken: 'wrong-token-0123456789' }) });
    expect(reply.status).toBe(403);
    expect(reply.body.code).toBe('INVALID_SETUP_TOKEN');
    expect(reply.sessionCookie).toBeNull();
    expect((await h.pool.query('SELECT count(*)::int AS n FROM users')).rows[0].n).toBe(0);
    const [entry] = await h.audits('setup.failure');
    expect(entry?.detail).toMatchObject({ reason: 'invalid_setup_token' });
    expect(JSON.stringify(entry)).not.toContain('wrong-token');
  });

  it('refuses a missing setup token', async () => {
    const reply = await h.send('POST', '/setup', { body: body({ setupToken: undefined }) });
    expect(reply.status).toBe(403);
  });

  it('applies the password policy', async () => {
    const reply = await h.send('POST', '/setup', { body: body({ password: 'password1234' }) });
    expect(reply.status).toBe(400);
    expect(reply.body.code).toBe('PASSWORD_TOO_COMMON');
  });

  it('happens once, even with concurrent requests', async () => {
    const replies = await Promise.all(
      Array.from({ length: 5 }, (_, i) => h.send('POST', '/setup', { body: body({ email: `owner${i}@example.test` }) })),
    );
    const statuses = replies.map((r) => r.status).sort();
    expect(statuses).toEqual([201, 409, 409, 409, 409]);
    expect(replies.filter((r) => r.status === 409).every((r) => r.body.code === 'SETUP_COMPLETE')).toBe(true);
    expect((await h.pool.query('SELECT count(*)::int AS n FROM users')).rows[0].n).toBe(1);
  });

  it('refuses setup once an owner exists, even with the right token', async () => {
    await h.setup();
    const reply = await h.send('POST', '/setup', { body: body({ email: 'second@example.test' }) });
    expect(reply.status).toBe(409);
    expect(reply.body.code).toBe('SETUP_COMPLETE');
  });
});

describeDb('first-run setup without a token', () => {
  it('works when OPENPHOTOS_SETUP_TOKEN_REQUIRED=false', async () => {
    const h = await dbHarness({ OPENPHOTOS_SETUP_TOKEN_REQUIRED: 'false' });
    try {
      const reply = await h.send('POST', '/setup', { body: { email: 'o@example.test', name: 'O', password: PASSWORD } });
      expect(reply.status).toBe(201);
    } finally {
      await h.close();
    }
  });
});
