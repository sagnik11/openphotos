// Passkeys against Postgres: the rows Better Auth writes in the Alembic-owned `passkeys` and
// `verifications` tables, sign-in, the audit log and the cascade on user deletion.
import { afterAll, beforeAll, beforeEach, expect, it } from 'vitest';
import { PUBLIC_URL, SECRET, send, unsignLikeFastApi } from '../helpers.ts';
import { SoftAuthenticator, challengeCookie, cookies } from '../webauthn.ts';
import { dbHarness, describeDb, type DbHarness } from './harness.ts';

const RP_ID = new URL(PUBLIC_URL).hostname;

describeDb('passkeys on Postgres', () => {
  let h: DbHarness;
  let owner: { id: string; cookie: string };

  beforeAll(async () => {
    h = await dbHarness();
  });
  afterAll(async () => {
    await h.close();
  });
  beforeEach(async () => {
    await h.pool.query('TRUNCATE audit_log, invites, passkeys, rate_limits, verifications, sessions, accounts, libraries, users CASCADE');
    owner = await h.setup();
  });

  async function register(cookie: string, authenticator: SoftAuthenticator) {
    const options = await h.send('GET', '/passkey/generate-register-options', { cookie });
    expect(options.status).toBe(200);
    return h.send('POST', '/passkey/verify-registration', {
      cookie: cookies(cookie, challengeCookie(options)),
      body: { response: authenticator.register(options.body), name: 'Phone' },
    });
  }

  async function signIn(authenticator: SoftAuthenticator) {
    const options = await h.send('GET', '/passkey/generate-authenticate-options');
    expect(options.status).toBe(200);
    return h.send('POST', '/passkey/verify-authentication', {
      cookie: challengeCookie(options),
      body: { response: authenticator.authenticate(options.body) },
    });
  }

  it('stores the credential, signs in with it and audits both', async () => {
    const authenticator = new SoftAuthenticator(PUBLIC_URL, RP_ID);
    const added = await register(owner.cookie, authenticator);
    expect(added.status).toBe(200);
    const rows = await h.pool.query(
      'SELECT user_id::text, name, credential_id, counter, device_type, backed_up, transports, public_key FROM passkeys',
    );
    expect(rows.rows).toHaveLength(1);
    expect(rows.rows[0]).toMatchObject({
      user_id: owner.id,
      name: 'Phone',
      credential_id: authenticator.id,
      counter: 0,
      device_type: 'singleDevice',
      backed_up: false,
      transports: 'internal',
    });
    expect(rows.rows[0].public_key.length).toBeGreaterThan(20);
    // The registration challenge was consumed.
    expect((await h.pool.query('SELECT count(*)::int AS n FROM verifications')).rows[0].n).toBe(0);

    const reply = await signIn(authenticator);
    expect(reply.status).toBe(200);
    const token = unsignLikeFastApi(reply.sessionCookie!.split('=')[1]!, SECRET);
    const session = await h.pool.query('SELECT user_id::text FROM sessions WHERE token = $1', [token]);
    expect(session.rows).toEqual([{ user_id: owner.id }]);
    expect((await h.pool.query('SELECT counter FROM passkeys')).rows[0].counter).toBe(1);

    const [add] = await h.audits('passkey.add');
    expect(add).toMatchObject({ actor_id: owner.id, target: owner.id });
    expect(JSON.stringify(add)).not.toContain(rows.rows[0].public_key);
    const logins = await h.audits('auth.login.success');
    expect(logins.at(-1)).toMatchObject({ actor_id: owner.id, detail: { method: 'passkey' } });
  });

  it('a disabled user cannot sign in with a passkey; a failure names the account in the audit log', async () => {
    const member = await h.invite(owner.cookie, 'member', 'member@example.test');
    const authenticator = new SoftAuthenticator(PUBLIC_URL, RP_ID);
    expect((await register(member.cookie, authenticator)).status).toBe(200);
    expect((await h.send('POST', '/admin/ban-user', { cookie: owner.cookie, body: { userId: member.id } })).status).toBe(200);
    const reply = await signIn(authenticator);
    expect(reply.status).toBe(403);
    expect((await h.pool.query('SELECT count(*)::int AS n FROM sessions WHERE user_id = $1', [member.id])).rows[0].n).toBe(0);
    const failure = (await h.audits('auth.login.failure')).at(-1);
    expect(failure).toMatchObject({ target: member.id, detail: { reason: 'account_disabled', method: 'passkey' } });
  });

  it('removing a passkey deletes the row, and deleting the user deletes their passkeys', async () => {
    const authenticator = new SoftAuthenticator(PUBLIC_URL, RP_ID);
    const added = await register(owner.cookie, authenticator);
    const removed = await h.send('POST', '/passkey/delete-passkey', { cookie: owner.cookie, body: { id: added.body.id } });
    expect(removed.status).toBe(200);
    expect((await h.pool.query('SELECT count(*)::int AS n FROM passkeys')).rows[0].n).toBe(0);
    expect((await signIn(authenticator)).status).toBe(401);

    const member = await h.invite(owner.cookie, 'member', 'member2@example.test');
    expect((await register(member.cookie, new SoftAuthenticator(PUBLIC_URL, RP_ID))).status).toBe(200);
    await h.pool.query('DELETE FROM users WHERE id = $1', [member.id]);
    expect((await h.pool.query('SELECT count(*)::int AS n FROM passkeys')).rows[0].n).toBe(0);
  });

  it('a credential id is unique across users', async () => {
    const member = await h.invite(owner.cookie, 'member', 'member3@example.test');
    const authenticator = new SoftAuthenticator(PUBLIC_URL, RP_ID);
    expect((await register(owner.cookie, authenticator)).status).toBe(200);
    // The same authenticator (same credential id) presented again for another account.
    const again = await register(member.cookie, authenticator);
    expect(again.status).not.toBe(200);
    expect((await h.pool.query('SELECT user_id::text FROM passkeys')).rows).toEqual([{ user_id: owner.id }]);
  });

  it('passkey sign-in is rate limited in Postgres', async () => {
    const limited = await dbHarness({ OPENPHOTOS_RATE_LIMIT_ENABLED: 'true' });
    try {
      const statuses: number[] = [];
      for (let i = 0; i < 6; i += 1) {
        const reply = await send(limited.handler, 'POST', '/passkey/verify-authentication', { body: { response: { id: 'x' } }, ip: '198.51.100.9' }, limited.config);
        statuses.push(reply.status);
      }
      expect(statuses[5]).toBe(429);
      const counters = await limited.pool.query("SELECT key FROM rate_limits WHERE key LIKE '%passkey%'");
      expect(counters.rowCount).toBeGreaterThan(0);
    } finally {
      await limited.close();
    }
  });
});
