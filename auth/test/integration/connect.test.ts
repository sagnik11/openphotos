// Connecting an app against the real tables: what the in-memory tests of src/connect.ts cannot see.
import { afterEach, beforeEach, expect, it } from 'vitest';
import { PASSWORD } from '../helpers.ts';
import { CLAUDE, CLAUDE_CODE, LOOPBACK, authorize, authorizeQuery, connect, consent, documents, newVerifier, refresh, token } from '../oauth.ts';
import { dbHarness, describeDb, type DbHarness } from './harness.ts';

const BOTH = 'photos.read photos.organise offline_access';
const NEW_PASSWORD = 'granite-willow-harbour-27';

describeDb('connected apps', () => {
  let h: DbHarness;
  let owner: { id: string; cookie: string };
  let member: { id: string; cookie: string };
  beforeEach(async () => {
    h = await dbHarness({}, documents().fetchClient as never);
    await h.pool.query("DELETE FROM settings WHERE key = 'agents'");
    owner = await h.setup();
    member = await h.invite(owner.cookie, 'member', 'member@example.test');
  });
  afterEach(async () => {
    await h.pool.query("DELETE FROM settings WHERE key = 'agents'");
    await h.close();
  });

  const count = async (table: string, userId: string) =>
    (await h.pool.query(`SELECT count(*)::int AS n FROM ${table} WHERE user_id = $1`, [userId])).rows[0].n as number;

  /** A connection, and a code that was given out and not used yet. */
  async function connected(cookie: string) {
    const { tokens } = await connect(h.handler, cookie);
    expect(tokens.status).toBe(200);
    const verifier = newVerifier();
    const page = await authorize(h.handler, authorizeQuery({ clientId: CLAUDE_CODE, redirectUri: LOOPBACK, verifier }), cookie);
    const answer = await consent(h.handler, page, cookie, 'photos.read offline_access');
    const code = new URL(answer.body.url).searchParams.get('code')!;
    return {
      refreshToken: tokens.body.refresh_token as string,
      pending: { grant_type: 'authorization_code', code, code_verifier: verifier, client_id: CLAUDE_CODE, redirect_uri: LOOPBACK },
    };
  }

  async function expectEnded(userId: string, was: Awaited<ReturnType<typeof connected>>) {
    for (const table of ['oauth_consents', 'oauth_refresh_tokens', 'oauth_access_tokens']) expect(await count(table, userId)).toBe(0);
    const again = await refresh(h.handler, was.refreshToken);
    expect([again.status, again.body.error]).toEqual([400, 'invalid_grant']);
    expect((await token(h.handler, was.pending)).body.error).toBe('invalid_grant');
  }

  it('goes the whole way, and keeps no token as it is', async () => {
    const { tokens } = await connect(h.handler, member.cookie);
    expect(tokens.body).toMatchObject({ token_type: 'Bearer', expires_in: 900, scope: 'photos.read offline_access' });
    const rows = await h.pool.query('SELECT token, scopes FROM oauth_refresh_tokens WHERE user_id = $1', [member.id]);
    expect(rows.rows).toHaveLength(1);
    expect(tokens.body.refresh_token).not.toContain(rows.rows[0].token);
    expect(rows.rows[0].scopes).toEqual(['photos.read', 'offline_access']);

    const next = await refresh(h.handler, tokens.body.refresh_token);
    expect(next.status).toBe(200);
    expect(next.body.refresh_token).not.toBe(tokens.body.refresh_token);
    expect(await h.audits('agent.connect')).toMatchObject([
      { actor_id: member.id, target: member.id, detail: { app: CLAUDE, permissions: ['photos.read'] } },
    ]);
  });

  it('keeps one connection for a person and an app, with what was allowed last', async () => {
    await connect(h.handler, member.cookie, { scope: BOTH, give: BOTH });
    await connect(h.handler, member.cookie, { scope: BOTH, give: 'photos.read offline_access' });
    const rows = await h.pool.query('SELECT scopes FROM oauth_consents WHERE user_id = $1', [member.id]);
    expect(rows.rows).toEqual([{ scopes: ['photos.read', 'offline_access'] }]);
  });

  it('a token that outlived its connection does not come back with the next one', async () => {
    const left = (await connect(h.handler, member.cookie)).tokens.body.refresh_token as string;
    const pending = (await connected(member.cookie)).pending;
    const others = (await connect(h.handler, owner.cookie)).tokens.body.refresh_token as string;
    // As a refresh in the moment of "Disconnect" leaves it: the connection is gone, its tokens are not.
    await h.pool.query('DELETE FROM oauth_consents WHERE user_id = $1', [member.id]);
    expect(await count('oauth_refresh_tokens', member.id)).toBe(2);

    const now = (await connect(h.handler, member.cookie)).tokens.body.refresh_token as string;
    const refused = await refresh(h.handler, left);
    expect([refused.status, refused.body.error]).toEqual([400, 'invalid_grant']);
    expect(await count('oauth_refresh_tokens', member.id)).toBe(1);
    expect((await refresh(h.handler, others)).status).toBe(200);
    // The same for a code that nobody has exchanged yet.
    await connect(h.handler, member.cookie, { clientId: CLAUDE_CODE, redirectUri: LOOPBACK });
    expect((await token(h.handler, pending)).body.error).toBe('invalid_grant');

    // Saying yes again while connected ends nothing.
    await connect(h.handler, member.cookie);
    expect((await refresh(h.handler, now)).status).toBe(200);
  });

  it('a new password ends them, and only those of this person', async () => {
    const was = await connected(member.cookie);
    const others = await connected(owner.cookie);
    const body = { currentPassword: PASSWORD, newPassword: NEW_PASSWORD };
    expect((await h.send('POST', '/change-password', { cookie: member.cookie, body })).status).toBe(200);
    await expectEnded(member.id, was);
    expect((await refresh(h.handler, others.refreshToken)).status).toBe(200);
    expect((await token(h.handler, others.pending)).status).toBe(200);
  });

  it('a reset link ends them', async () => {
    const was = await connected(member.cookie);
    const link = await h.send('POST', '/admin/create-reset-link', { cookie: owner.cookie, body: { userId: member.id } });
    const reset = await h.send('POST', '/link/reset-password', { body: { token: link.body.token, newPassword: NEW_PASSWORD } });
    expect(reset.status).toBe(200);
    await expectEnded(member.id, was);
  });

  it('disabling an account ends them', async () => {
    const was = await connected(member.cookie);
    expect((await h.send('POST', '/admin/ban-user', { cookie: owner.cookie, body: { userId: member.id } })).status).toBe(200);
    await expectEnded(member.id, was);
  });

  it('the switch of the owner stops everything and forgets nothing', async () => {
    const was = await connected(member.cookie);
    await h.pool.query(`INSERT INTO settings (key, value) VALUES ('agents', 'false'::jsonb)`);
    const page = await authorize(h.handler, authorizeQuery({ verifier: newVerifier() }), member.cookie);
    expect(page.search).toBe('?error=off');
    expect((await refresh(h.handler, was.refreshToken)).body.error).toBe('invalid_grant');
    await h.pool.query("UPDATE settings SET value = 'true'::jsonb WHERE key = 'agents'");
    expect((await refresh(h.handler, was.refreshToken)).status).toBe(200);
  });
});
