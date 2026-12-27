import { createHash } from 'node:crypto';
import { afterEach, beforeEach, expect, it } from 'vitest';
import { PASSWORD, PUBLIC_URL } from '../helpers.ts';
import { dbHarness, describeDb, type DbHarness } from './harness.ts';

describeDb('invites', () => {
  let h: DbHarness;
  let owner: { id: string; cookie: string };
  beforeEach(async () => {
    h = await dbHarness();
    owner = await h.setup();
  });
  afterEach(async () => {
    await h.close();
  });

  const accept = (token: string, extra: Record<string, unknown> = {}) =>
    h.send('POST', '/invite/accept', {
      body: { token, email: 'maya@example.test', name: 'Maya', password: PASSWORD, acknowledgeOperatorAccess: true, ...extra },
    });

  it('creates a single-use link and stores only its hash', async () => {
    const created = await h.send('POST', '/invite/create', { cookie: owner.cookie, body: { role: 'member' } });
    expect(created.status).toBe(201);
    expect(created.body.link).toBe(`${PUBLIC_URL}/invite#${created.body.token}`);
    expect(created.headers.get('cache-control')).toBe('no-store');
    const stored = await h.pool.query('SELECT token_hash FROM invites');
    expect(stored.rows[0].token_hash).toEqual(createHash('sha256').update(created.body.token).digest());
    const [entry] = await h.audits('invite.create');
    expect(entry).toMatchObject({ actor_id: owner.id, detail: { role: 'member' } });
    expect(JSON.stringify(entry)).not.toContain(created.body.token);
  });

  it('accepting creates a member (no library: the server creates it) and signs in', async () => {
    const { body } = await h.send('POST', '/invite/create', { cookie: owner.cookie, body: { role: 'member' } });
    const inspected = await h.send('POST', '/link/inspect', { body: { token: body.token } });
    expect(inspected.body).toMatchObject({ purpose: 'invite', role: 'member', email: null });

    const reply = await accept(body.token);
    expect(reply.status).toBe(201);
    expect(reply.body.user).toMatchObject({ email: 'maya@example.test', role: 'member' });
    expect(reply.body).not.toHaveProperty('libraryId');
    expect(reply.sessionCookie).toBeTruthy();
    // Libraries need a key wrapped under the master key, which only the server holds.
    expect((await h.pool.query('SELECT count(*)::int AS n FROM libraries')).rows[0].n).toBe(0);
    const [entry] = await h.audits('invite.accept');
    expect(entry).toMatchObject({ actor_id: reply.body.user.id, detail: { invite_id: body.id, role: 'member' } });

    // Single use.
    const again = await accept(body.token, { email: 'other@example.test' });
    expect(again.status).toBe(410);
    expect(again.body.code).toBe('LINK_USED');
  });

  it('can be used once under concurrency', async () => {
    const { body } = await h.send('POST', '/invite/create', { cookie: owner.cookie, body: { role: 'member' } });
    const replies = await Promise.all([accept(body.token, { email: 'a@example.test' }), accept(body.token, { email: 'b@example.test' })]);
    expect(replies.map((r) => r.status).sort()).toEqual([201, 410]);
  });

  it('needs the operator-access acknowledgement', async () => {
    const { body } = await h.send('POST', '/invite/create', { cookie: owner.cookie, body: { role: 'member' } });
    const reply = await accept(body.token, { acknowledgeOperatorAccess: false });
    expect(reply.status).toBe(400);
    expect(reply.body.code).toBe('ACKNOWLEDGEMENT_REQUIRED');
  });

  it('expires', async () => {
    const { body } = await h.send('POST', '/invite/create', { cookie: owner.cookie, body: { role: 'member' } });
    await h.pool.query("UPDATE invites SET expires_at = now() - interval '1 second'");
    const reply = await accept(body.token);
    expect(reply.status).toBe(410);
    expect(reply.body.code).toBe('LINK_EXPIRED');
  });

  it('refuses unknown and malformed tokens alike', async () => {
    for (const token of ['x'.repeat(43), 'short', 'a b c d e f g h i j k l']) {
      const reply = await accept(token);
      expect(reply.status).toBe(404);
      expect(reply.body.code).toBe('LINK_INVALID');
    }
  });

  it('refuses an email that already has an account', async () => {
    const { body } = await h.send('POST', '/invite/create', { cookie: owner.cookie, body: { role: 'member' } });
    const reply = await accept(body.token, { email: 'OWNER@example.test' });
    expect(reply.status).toBe(409);
    expect(reply.body.code).toBe('EMAIL_TAKEN');
  });

  it('applies the password policy with the new name and email', async () => {
    const { body } = await h.send('POST', '/invite/create', { cookie: owner.cookie, body: { role: 'member' } });
    const reply = await accept(body.token, { password: 'mayasmith-2026', name: 'Maya Smith' });
    expect(reply.status).toBe(400);
    expect(reply.body.code).toBe('PASSWORD_TOO_COMMON');
  });

  it('admins invite members only; members cannot invite', async () => {
    const admin = await h.invite(owner.cookie, 'admin', 'admin@example.test');
    expect((await h.send('POST', '/invite/create', { cookie: admin.cookie, body: { role: 'member' } })).status).toBe(201);
    for (const role of ['admin', 'owner']) {
      expect((await h.send('POST', '/invite/create', { cookie: admin.cookie, body: { role } })).status).toBe(403);
    }
    const member = await h.invite(owner.cookie, 'member', 'member@example.test');
    expect((await h.send('POST', '/invite/create', { cookie: member.cookie, body: { role: 'member' } })).status).toBe(403);
    expect((await h.send('GET', '/invite/list', { cookie: member.cookie })).status).toBe(403);
  });

  it('can be listed and revoked', async () => {
    const { body } = await h.send('POST', '/invite/create', { cookie: owner.cookie, body: { role: 'member' } });
    const list = await h.send('GET', '/invite/list', { cookie: owner.cookie });
    expect(list.body.map((l: { id: string }) => l.id)).toEqual([body.id]);
    expect(JSON.stringify(list.body)).not.toContain(body.token);
    expect((await h.send('POST', '/invite/revoke', { cookie: owner.cookie, body: { id: body.id } })).status).toBe(200);
    expect((await accept(body.token)).status).toBe(404);
    expect((await h.send('POST', '/invite/revoke', { cookie: owner.cookie, body: { id: body.id } })).status).toBe(404);
  });

  it('needs a recent sign-in to create', async () => {
    await h.pool.query("UPDATE sessions SET created_at = now() - interval '13 hours'");
    const reply = await h.send('POST', '/invite/create', { cookie: owner.cookie, body: { role: 'member' } });
    expect(reply.status).toBe(403);
    expect(reply.body.code).toBe('SESSION_NOT_FRESH');
  });

  it('an invite to the server makes an account that may see the shared library, and says so while it is on', async () => {
    const { body } = await h.send('POST', '/invite/create', { cookie: owner.cookie, body: { role: 'member' } });
    const sees = async () => (await h.send('POST', '/link/inspect', { body: { token: body.token } })).body;
    expect(await sees()).toMatchObject({ sees: 'own', locations: false });
    const set = (key: string) => h.pool.query("INSERT INTO settings (key, value) VALUES ($1, 'true'::jsonb)", [key]);
    await set('library.shared');
    expect(await sees()).toMatchObject({ sees: 'everyone', locations: false });
    await set('library.shared_locations');
    expect(await sees()).toMatchObject({ sees: 'everyone', locations: true });
    const reply = await accept(body.token);
    expect(reply.status).toBe(201);
    const row = await h.pool.query('SELECT library_access FROM users WHERE id = $1', [reply.body.user.id]);
    expect(row.rows[0].library_access).toBe('all');
    // Only people with a link get in: there is no sign-up beside it.
    const signUp = await h.send('POST', '/sign-up/email', { body: { email: 'stranger@example.test', name: 'S', password: PASSWORD } });
    expect(signUp.status).toBeGreaterThanOrEqual(400);
    expect((await h.pool.query("SELECT count(*)::int AS n FROM users WHERE email = 'stranger@example.test'")).rows[0].n).toBe(0);
  });
});
