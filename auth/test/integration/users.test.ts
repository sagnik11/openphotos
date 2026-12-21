import { afterEach, beforeEach, expect, it } from 'vitest';
import { PASSWORD } from '../helpers.ts';
import { dbHarness, describeDb, type DbHarness } from './harness.ts';

describeDb('roles, disabling and reset links', () => {
  let h: DbHarness;
  let owner: { id: string; cookie: string };
  beforeEach(async () => {
    h = await dbHarness();
    owner = await h.setup();
  });
  afterEach(async () => {
    await h.close();
  });

  const countSessions = async (userId: string) =>
    (await h.pool.query('SELECT count(*)::int AS n FROM sessions WHERE user_id = $1', [userId])).rows[0].n as number;

  it('changes roles and audits the change', async () => {
    const member = await h.invite(owner.cookie, 'member', 'member@example.test');
    const reply = await h.send('POST', '/admin/set-role', { cookie: owner.cookie, body: { userId: member.id, role: 'admin' } });
    expect(reply.status).toBe(200);
    expect((await h.pool.query('SELECT role FROM users WHERE id = $1', [member.id])).rows[0].role).toBe('admin');
    const [entry] = await h.audits('user.role_change');
    expect(entry).toMatchObject({ actor_id: owner.id, target: member.id, detail: { from_role: 'member', to_role: 'admin' } });
  });

  it('a demoted admin loses the invites they may no longer create', async () => {
    const admin = await h.invite(owner.cookie, 'admin', 'admin@example.test');
    await h.send('POST', '/invite/create', { cookie: admin.cookie, body: { role: 'member' } });
    await h.send('POST', '/admin/set-role', { cookie: owner.cookie, body: { userId: admin.id, role: 'member' } });
    const pending = await h.pool.query('SELECT count(*)::int AS n FROM invites WHERE created_by = $1 AND used_at IS NULL', [admin.id]);
    expect(pending.rows[0].n).toBe(0);
  });

  it('owners cannot demote or disable themselves', async () => {
    for (const [path, body] of [
      ['/admin/set-role', { userId: owner.id, role: 'member' }],
      ['/admin/ban-user', { userId: owner.id }],
    ] as const) {
      expect((await h.send('POST', path, { cookie: owner.cookie, body })).status).toBe(400);
    }
    expect((await h.pool.query('SELECT role, banned FROM users WHERE id = $1', [owner.id])).rows[0]).toEqual({ role: 'owner', banned: false });
  });

  it('the database keeps at least one active owner, even when two owners demote each other at once', async () => {
    const second = await h.invite(owner.cookie, 'owner', 'second@example.test');
    const replies = await Promise.all([
      h.send('POST', '/admin/set-role', { cookie: owner.cookie, body: { userId: second.id, role: 'member' } }),
      h.send('POST', '/admin/set-role', { cookie: second.cookie, body: { userId: owner.id, role: 'member' } }),
    ]);
    const active = await h.pool.query("SELECT count(*)::int AS n FROM users WHERE role = 'owner' AND NOT banned");
    expect(active.rows[0].n).toBeGreaterThanOrEqual(1);
    // One demotion went through. The other was refused: 403 when the demoted owner's request
    // was checked after the first finished, 500 when the trigger stopped it mid-race.
    const statuses = replies.map((r) => r.status).sort();
    expect(statuses[0]).toBe(200);
    expect([403, 500]).toContain(statuses[1]);
  });

  it('disabling ends every session at once and blocks sign-in', async () => {
    const member = await h.invite(owner.cookie, 'member', 'member@example.test');
    await h.signIn('member@example.test');
    expect(await countSessions(member.id)).toBe(2);
    const reply = await h.send('POST', '/admin/ban-user', { cookie: owner.cookie, body: { userId: member.id } });
    expect(reply.status).toBe(200);
    expect(await countSessions(member.id)).toBe(0);
    expect((await h.send('GET', '/get-session', { cookie: member.cookie })).body).toBeNull();
    const signIn = await h.signIn('member@example.test');
    expect(signIn.status).toBe(403);
    expect(signIn.body.code).toBe('BANNED_USER');
    expect(await h.audits('user.disable')).toHaveLength(1);
    expect((await h.audits('auth.login.failure')).at(-1)).toMatchObject({ target: member.id, detail: { reason: 'account_disabled' } });

    expect((await h.send('POST', '/admin/unban-user', { cookie: owner.cookie, body: { userId: member.id } })).status).toBe(200);
    expect((await h.signIn('member@example.test')).status).toBe(200);
    expect(await h.audits('user.enable')).toHaveLength(1);
  });

  it('admins cannot manage users', async () => {
    const admin = await h.invite(owner.cookie, 'admin', 'admin@example.test');
    const member = await h.invite(owner.cookie, 'member', 'member@example.test');
    expect((await h.send('POST', '/admin/ban-user', { cookie: admin.cookie, body: { userId: member.id } })).status).toBe(403);
    expect((await h.send('POST', '/admin/set-role', { cookie: admin.cookie, body: { userId: member.id, role: 'admin' } })).status).toBe(403);
  });

  it('owner-issued reset links set a new password and end the old sessions', async () => {
    const member = await h.invite(owner.cookie, 'member', 'member@example.test');
    const link = await h.send('POST', '/admin/create-reset-link', { cookie: owner.cookie, body: { userId: member.id } });
    expect(link.status).toBe(201);
    // Issuing a link does not sign the user out.
    expect(await countSessions(member.id)).toBe(1);

    const inspected = await h.send('POST', '/link/inspect', { body: { token: link.body.token } });
    expect(inspected.body).toMatchObject({ purpose: 'reset', email: 'member@example.test', invitedBy: null });

    const reset = await h.send('POST', '/link/reset-password', { body: { token: link.body.token, newPassword: 'harbour violet tandem' } });
    expect(reset.status).toBe(200);
    expect(reset.sessionCookie).toBeTruthy();
    expect((await h.send('GET', '/get-session', { cookie: member.cookie })).body).toBeNull();
    expect(await countSessions(member.id)).toBe(1);
    expect((await h.signIn('member@example.test', PASSWORD)).status).toBe(401);
    expect((await h.signIn('member@example.test', 'harbour violet tandem')).status).toBe(200);

    const again = await h.send('POST', '/link/reset-password', { body: { token: link.body.token, newPassword: 'another fine password' } });
    expect(again.status).toBe(410);
    expect(await h.audits('user.reset_link.create')).toHaveLength(1);
    expect(await h.audits('user.password_reset')).toHaveLength(1);
  });

  it('reset links: not for yourself, not for disabled users, only one pending', async () => {
    expect((await h.send('POST', '/admin/create-reset-link', { cookie: owner.cookie, body: { userId: owner.id } })).status).toBe(400);
    const member = await h.invite(owner.cookie, 'member', 'member@example.test');
    const first = await h.send('POST', '/admin/create-reset-link', { cookie: owner.cookie, body: { userId: member.id } });
    await h.send('POST', '/admin/create-reset-link', { cookie: owner.cookie, body: { userId: member.id } });
    expect((await h.send('POST', '/link/inspect', { body: { token: first.body.token } })).status).toBe(404);
    await h.send('POST', '/admin/ban-user', { cookie: owner.cookie, body: { userId: member.id } });
    const banned = await h.send('POST', '/admin/create-reset-link', { cookie: owner.cookie, body: { userId: member.id } });
    expect(banned.status).toBe(409);
  });

  it('sign-in failures do not reveal whether the account exists', async () => {
    const unknown = await h.signIn('nobody@example.test', 'whatever-password-1');
    const wrong = await h.signIn('owner@example.test', 'whatever-password-1');
    expect(unknown.status).toBe(401);
    expect(unknown.body).toEqual(wrong.body);
    const failures = await h.audits('auth.login.failure');
    expect(failures.map((f) => f.target)).toEqual([null, owner.id]);
    expect(JSON.stringify(failures)).not.toContain('nobody@example.test');
  });

  it('rate-limit counters live in Postgres', async () => {
    const limited = await dbHarness({ OPENPHOTOS_RATE_LIMIT_ENABLED: 'true' });
    try {
      for (let i = 0; i < 5; i++) await limited.signIn('nobody@example.test', 'whatever-password-1');
      expect((await limited.signIn('nobody@example.test', 'whatever-password-1')).status).toBe(429);
      const rows = await limited.pool.query('SELECT key, count FROM rate_limits');
      expect(rows.rows.some((r) => String(r.key).includes('/sign-in/email'))).toBe(true);
    } finally {
      await limited.close();
    }
  });
});
