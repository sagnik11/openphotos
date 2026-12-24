// Better Auth's own routes with the production options (src/auth.ts), on an in-memory database.
// The OpenPhotos endpoints that write SQL directly (setup, invites, reset links) and everything
// that depends on Postgres are covered by test/integration against a real database.
import { describe, expect, it } from 'vitest';
import { CSRF_HEADER } from '../../src/guard.ts';
import { PASSWORD, SECRET, memoryHarness, send, signLikeFastApi, unsignLikeFastApi } from '../helpers.ts';

// The cross-language vector, also in server/tests/auth/test_session_units.py.
const CONTRACT = {
  secret: 'openphotos-contract-test-secret-0123456789',
  token: 'AbCdEfGhIjKlMnOpQrStUvWxYz012345',
  cookie: 'AbCdEfGhIjKlMnOpQrStUvWxYz012345.IAbkPQQlZl21ZdSxk%2FouJKy6T%2FH9IcHPPUt9fb1IJ%2F4%3D',
};

const HOUR = 3600 * 1000;
const DAY = 24 * HOUR;

function sessionRow(db: Record<string, Record<string, unknown>[]>, token: string) {
  const row = db.sessions!.find((s) => s.token === token);
  if (!row) throw new Error('no such session');
  return row;
}

function tokenOf(cookie: string): string {
  return unsignLikeFastApi(cookie.slice(cookie.indexOf('=') + 1), SECRET)!;
}

describe('session cookie contract', () => {
  it('matches the vector the Python server checks', () => {
    expect(signLikeFastApi(CONTRACT.token, CONTRACT.secret)).toBe(CONTRACT.cookie);
  });

  it('is what Better Auth sets on sign-in, and FastAPI can verify it', async () => {
    const h = await memoryHarness();
    const user = await h.addUser();
    const reply = await h.signIn(user.email);
    expect(reply.status).toBe(200);
    const header = reply.setCookies.find((c) => c.startsWith('__Host-openphotos.session_token='))!;
    expect(header).toBeDefined();
    const attributes = header.split(';').map((part) => part.trim().toLowerCase());
    expect(attributes).toEqual(expect.arrayContaining(['path=/', 'httponly', 'secure', 'samesite=lax']));
    expect(attributes.some((a) => a.startsWith('domain='))).toBe(false);
    expect(attributes).toContain(`max-age=${30 * 24 * 3600}`);

    const value = reply.sessionCookie!.slice(reply.sessionCookie!.indexOf('=') + 1);
    const token = unsignLikeFastApi(value, SECRET);
    expect(token).toMatch(/^[A-Za-z0-9]{32}$/);
    expect(value).toBe(signLikeFastApi(token!, SECRET));
    expect(sessionRow(h.db, token!).user_id).toBe(user.id);
  });

  it('drops the __Host- prefix and Secure only when secure cookies are off', async () => {
    const h = await memoryHarness({ OPENPHOTOS_COOKIE_SECURE: 'false', OPENPHOTOS_PUBLIC_URL: 'http://localhost:5173' });
    const user = await h.addUser();
    const reply = await send(h.handler, 'POST', '/sign-in/email', { body: { email: user.email, password: PASSWORD }, origin: 'http://localhost:5173' }, h.config);
    expect(reply.status).toBe(200);
    const header = reply.setCookies.find((c) => c.startsWith('openphotos.session_token='))!;
    expect(header).toBeDefined();
    expect(header.toLowerCase()).not.toContain('secure');
    expect(header.toLowerCase()).toContain('httponly');
  });

  it('has no session data in other cookies (no cookie cache)', async () => {
    const h = await memoryHarness();
    const user = await h.addUser();
    const reply = await h.signIn(user.email);
    expect(reply.setCookies.some((c) => c.includes('session_data'))).toBe(false);
  });
});

describe('route allowlist and CSRF', () => {
  it.each([
    ['POST', '/sign-up/email'],
    ['POST', '/request-password-reset'],
    ['POST', '/reset-password'],
    ['POST', '/delete-user'],
    ['POST', '/change-email'],
    ['POST', '/admin/impersonate-user'],
    ['POST', '/admin/create-user'],
    ['POST', '/admin/remove-user'],
    ['POST', '/admin/set-user-password'],
    ['POST', '/sign-in/social'],
    ['GET', '/list-accounts'],
    ['GET', '/does-not-exist'],
  ])('%s %s is not reachable', async (method, path) => {
    const h = await memoryHarness();
    const reply = await send(h.handler, method, path, { body: method === 'POST' ? {} : undefined });
    expect(reply.status).toBe(404);
    expect(reply.body.code).toBe('NOT_FOUND');
  });

  it('refuses the wrong method', async () => {
    const h = await memoryHarness();
    expect((await send(h.handler, 'GET', '/sign-in/email')).status).toBe(405);
  });

  it('needs the CSRF header on unsafe requests', async () => {
    const h = await memoryHarness();
    const user = await h.addUser();
    const reply = await send(h.handler, 'POST', '/sign-in/email', { body: { email: user.email, password: PASSWORD }, csrf: false });
    expect(reply.status).toBe(403);
    expect(reply.body.code).toBe('CSRF_FAILED');
    expect(reply.sessionCookie).toBeNull();
  });

  it.each(['cross-site', 'same-site'])('refuses Sec-Fetch-Site: %s', async (site) => {
    const h = await memoryHarness();
    const reply = await send(h.handler, 'POST', '/sign-out', { headers: { 'sec-fetch-site': site } });
    expect(reply.status).toBe(403);
    expect(reply.body.code).toBe('CSRF_FAILED');
  });

  it('refuses cookie-bearing requests from an untrusted origin (Better Auth origin check)', async () => {
    const h = await memoryHarness();
    const user = await h.addUser();
    const { sessionCookie } = await h.signIn(user.email);
    const reply = await send(h.handler, 'POST', '/sign-out', { cookie: sessionCookie, origin: 'https://evil.example', headers: { [CSRF_HEADER]: '1' } });
    expect(reply.status).toBe(403);
    // Still signed in.
    const session = await send(h.handler, 'GET', '/get-session', { cookie: sessionCookie });
    expect(session.body?.user?.id).toBe(user.id);
  });

  it('marks every response no-store', async () => {
    const h = await memoryHarness();
    const reply = await send(h.handler, 'GET', '/get-session');
    expect(reply.headers.get('cache-control')).toBe('no-store');
    expect(reply.headers.get('x-content-type-options')).toBe('nosniff');
  });
});

describe('sign-in', () => {
  it('answers the same for an unknown email and a wrong password', async () => {
    const h = await memoryHarness();
    const user = await h.addUser();
    const unknown = await h.signIn('nobody@example.test', 'whatever-password-1');
    const wrong = await h.signIn(user.email, 'whatever-password-1');
    expect(unknown.status).toBe(401);
    expect(wrong.status).toBe(401);
    expect(unknown.body).toEqual(wrong.body);
    expect(unknown.sessionCookie).toBeNull();
  });

  it('is case-insensitive in the email', async () => {
    const h = await memoryHarness();
    const user = await h.addUser({ email: 'maya@example.test' });
    expect((await h.signIn('Maya@Example.TEST')).status).toBe(200);
    expect(user.email).toBe('maya@example.test');
  });

  it('refuses a disabled user only after the right password', async () => {
    const h = await memoryHarness();
    await h.addUser();
    const banned = await h.addUser({ role: 'member', banned: true });
    const wrong = await h.signIn(banned.email, 'whatever-password-1');
    expect(wrong.status).toBe(401);
    const right = await h.signIn(banned.email);
    expect(right.status).toBe(403);
    expect(right.body.code).toBe('BANNED_USER');
    expect(right.sessionCookie).toBeNull();
  });

  it('writes audit entries without the email or password', async () => {
    const h = await memoryHarness();
    const user = await h.addUser();
    await h.signIn(user.email, 'whatever-password-1');
    await h.signIn(user.email);
    expect(h.audits.map((a) => a.action)).toEqual(['auth.login.failure', 'auth.login.success']);
    expect(h.audits[0]!.detail).toEqual({ reason: 'invalid_credentials', ip: '203.0.113.10' });
    expect(h.audits[1]).toMatchObject({ actorId: user.id, target: user.id, detail: { method: 'password', ip: '203.0.113.10' } });
    expect(JSON.stringify(h.audits)).not.toContain(user.email);
    expect(JSON.stringify(h.audits)).not.toContain('whatever-password-1');
  });

  it('is rate limited per client address', async () => {
    const h = await memoryHarness();
    const user = await h.addUser();
    const statuses = [];
    for (let i = 0; i < 6; i++) statuses.push((await h.signIn(user.email, 'whatever-password-1', '198.51.100.7')).status);
    expect(statuses).toEqual([401, 401, 401, 401, 401, 429]);
    expect((await h.signIn(user.email, PASSWORD, '198.51.100.8')).status).toBe(200);
  });

  it('records the client address the HTTP server resolved', async () => {
    const h = await memoryHarness();
    const user = await h.addUser();
    const reply = await h.signIn(user.email, PASSWORD, '198.51.100.9');
    expect(sessionRow(h.db, tokenOf(reply.sessionCookie!)).ip_address).toBe('198.51.100.9');
  });
});

describe('sessions', () => {
  it('get-session returns the user for a valid cookie and nothing otherwise', async () => {
    const h = await memoryHarness();
    const user = await h.addUser();
    const { sessionCookie } = await h.signIn(user.email);
    const ok = await send(h.handler, 'GET', '/get-session', { cookie: sessionCookie });
    expect(ok.body.user).toMatchObject({ id: user.id, role: 'owner' });
    const eq = sessionCookie!.indexOf('=');
    const first = sessionCookie![eq + 1];
    const tampered = `${sessionCookie!.slice(0, eq + 1)}${first === 'A' ? 'B' : 'A'}${sessionCookie!.slice(eq + 2)}`;
    expect((await send(h.handler, 'GET', '/get-session', { cookie: tampered })).body).toBeNull();
    expect((await send(h.handler, 'GET', '/get-session')).body).toBeNull();
  });

  it('never extends a session past its absolute lifetime', async () => {
    const h = await memoryHarness();
    const user = await h.addUser();
    const { sessionCookie } = await h.signIn(user.email);
    const row = sessionRow(h.db, tokenOf(sessionCookie!));
    const createdAt = new Date(Date.now() - 89.5 * DAY);
    row.created_at = createdAt;
    row.expires_at = new Date(Date.now() + DAY); // old enough to be refreshed
    const before = (row.expires_at as Date).getTime();
    expect((await send(h.handler, 'GET', '/get-session', { cookie: sessionCookie })).body.needsRefresh).toBe(true);
    expect(new Date(row.expires_at as Date).getTime()).toBe(before); // GET only reads
    await send(h.handler, 'POST', '/get-session', { cookie: sessionCookie });
    const expiresAt = new Date(row.expires_at as Date).getTime();
    expect(expiresAt).toBe(createdAt.getTime() + 90 * DAY);
    expect(expiresAt).toBeLessThan(before);
  });

  it('moves the expiry only for our own pages', async () => {
    const h = await memoryHarness();
    const user = await h.addUser();
    const { sessionCookie } = await h.signIn(user.email);
    expect((await send(h.handler, 'POST', '/get-session', { cookie: sessionCookie, csrf: false })).status).toBe(403);
    expect((await send(h.handler, 'POST', '/get-session', { cookie: sessionCookie, origin: 'https://evil.example.test' })).status).toBe(403);
  });

  it('caps a new session at the absolute lifetime when it is shorter than the idle expiry', async () => {
    const h = await memoryHarness({ OPENPHOTOS_SESSION_IDLE_DAYS: '30', OPENPHOTOS_SESSION_MAX_DAYS: '7' });
    const user = await h.addUser();
    const { sessionCookie } = await h.signIn(user.email);
    const expiresAt = new Date(sessionRow(h.db, tokenOf(sessionCookie!)).expires_at as Date).getTime();
    expect(expiresAt).toBeLessThanOrEqual(Date.now() + 7 * DAY);
    expect(expiresAt).toBeGreaterThan(Date.now() + 6 * DAY);
  });

  it('sign-out deletes the session', async () => {
    const h = await memoryHarness();
    const user = await h.addUser();
    const { sessionCookie } = await h.signIn(user.email);
    expect((await send(h.handler, 'POST', '/sign-out', { cookie: sessionCookie })).status).toBe(200);
    expect(h.db.sessions).toHaveLength(0);
  });
});

describe('account changes', () => {
  it('applies the password policy to password changes', async () => {
    const h = await memoryHarness();
    const user = await h.addUser();
    const { sessionCookie } = await h.signIn(user.email);
    const reply = await send(h.handler, 'POST', '/change-password', {
      cookie: sessionCookie,
      body: { currentPassword: PASSWORD, newPassword: 'password1234' },
    });
    expect(reply.status).toBe(400);
    expect(reply.body.code).toBe('PASSWORD_TOO_COMMON');
  });

  it('signs out other sessions on a password change, and audits it', async () => {
    const h = await memoryHarness();
    const user = await h.addUser();
    const first = await h.signIn(user.email);
    const second = await h.signIn(user.email);
    const reply = await send(h.handler, 'POST', '/change-password', {
      cookie: second.sessionCookie,
      body: { currentPassword: PASSWORD, newPassword: 'harbour violet tandem', revokeOtherSessions: false },
    });
    expect(reply.status).toBe(200);
    expect((await send(h.handler, 'GET', '/get-session', { cookie: first.sessionCookie })).body).toBeNull();
    expect(h.audits.at(-1)).toMatchObject({ action: 'user.password_change', actorId: user.id });
    expect((await h.signIn(user.email, 'harbour violet tandem')).status).toBe(200);
  });

  it('audits a wrong current password', async () => {
    const h = await memoryHarness();
    const user = await h.addUser();
    const { sessionCookie } = await h.signIn(user.email);
    const reply = await send(h.handler, 'POST', '/change-password', {
      cookie: sessionCookie,
      body: { currentPassword: 'not-the-password-1', newPassword: 'harbour violet tandem' },
    });
    expect(reply.status).toBe(400);
    expect(h.audits.at(-1)).toMatchObject({ action: 'user.password_change.failure', detail: { reason: 'invalid_current_password' } });
  });

  it('lets users change their display name and nothing else', async () => {
    const h = await memoryHarness();
    const user = await h.addUser({ role: 'member' });
    const { sessionCookie } = await h.signIn(user.email);
    expect((await send(h.handler, 'POST', '/update-user', { cookie: sessionCookie, body: { name: 'Maya' } })).status).toBe(200);
    for (const body of [{ role: 'owner' }, { name: 'Maya', role: 'owner' }, { image: 'https://x' }, { name: '' }]) {
      const reply = await send(h.handler, 'POST', '/update-user', { cookie: sessionCookie, body });
      expect(reply.status).toBe(400);
    }
    expect(h.db.users!.find((u) => u.id === user.id)).toMatchObject({ display_name: 'Maya', role: 'member' });
  });
});

describe('user management (admin plugin)', () => {
  async function ownerAndMember() {
    const h = await memoryHarness();
    const owner = await h.addUser({ role: 'owner' });
    const member = await h.addUser({ role: 'member' });
    const ownerCookie = (await h.signIn(owner.email)).sessionCookie;
    const memberCookie = (await h.signIn(member.email)).sessionCookie;
    return { h, owner, member, ownerCookie, memberCookie };
  }

  it('is owner-only', async () => {
    const { h, owner, memberCookie } = await ownerAndMember();
    expect((await send(h.handler, 'GET', '/admin/list-users', { cookie: memberCookie })).status).toBe(403);
    const reply = await send(h.handler, 'POST', '/admin/set-role', { cookie: memberCookie, body: { userId: owner.id, role: 'member' } });
    expect(reply.status).toBe(403);
    expect(h.db.users!.find((u) => u.id === owner.id)!.role).toBe('owner');
  });

  it('refuses changes to your own account', async () => {
    const { h, owner, ownerCookie } = await ownerAndMember();
    for (const [path, body] of [
      ['/admin/set-role', { userId: owner.id, role: 'member' }],
      ['/admin/ban-user', { userId: owner.id }],
    ] as const) {
      const reply = await send(h.handler, 'POST', path, { cookie: ownerCookie, body });
      expect(reply.status).toBe(400);
      expect(reply.body.code).toBe('CANNOT_CHANGE_SELF');
    }
  });

  it('accepts exactly one known role', async () => {
    const { h, member, ownerCookie } = await ownerAndMember();
    for (const role of [['owner', 'admin'], 'superuser', '']) {
      const reply = await send(h.handler, 'POST', '/admin/set-role', { cookie: ownerCookie, body: { userId: member.id, role } });
      expect(reply.status).toBe(400);
    }
    const ok = await send(h.handler, 'POST', '/admin/set-role', { cookie: ownerCookie, body: { userId: member.id, role: 'admin' } });
    expect(ok.status).toBe(200);
    expect(h.db.users!.find((u) => u.id === member.id)!.role).toBe('admin');
  });

  it('needs a recent sign-in', async () => {
    const { h, member, ownerCookie } = await ownerAndMember();
    sessionRow(h.db, tokenOf(ownerCookie!)).created_at = new Date(Date.now() - 13 * HOUR);
    const reply = await send(h.handler, 'POST', '/admin/ban-user', { cookie: ownerCookie, body: { userId: member.id } });
    expect(reply.status).toBe(403);
    expect(reply.body.code).toBe('SESSION_NOT_FRESH');
  });

  it('disabling a user ends their sessions at once', async () => {
    const { h, owner, member, ownerCookie, memberCookie } = await ownerAndMember();
    const reply = await send(h.handler, 'POST', '/admin/ban-user', { cookie: ownerCookie, body: { userId: member.id } });
    expect(reply.status).toBe(200);
    expect((await send(h.handler, 'GET', '/get-session', { cookie: memberCookie })).body).toBeNull();
    expect(h.db.sessions!.every((s) => s.user_id !== member.id)).toBe(true);
    expect(h.audits.at(-1)).toMatchObject({ action: 'user.disable', actorId: owner.id, target: member.id });
    expect((await h.signIn(member.email)).status).toBe(403);

    expect((await send(h.handler, 'POST', '/admin/unban-user', { cookie: ownerCookie, body: { userId: member.id } })).status).toBe(200);
    expect(h.audits.at(-1)).toMatchObject({ action: 'user.enable', target: member.id });
    expect((await h.signIn(member.email)).status).toBe(200);
  });

  it('does not offer impersonation', async () => {
    const { h, member, ownerCookie } = await ownerAndMember();
    const reply = await send(h.handler, 'POST', '/admin/impersonate-user', { cookie: ownerCookie, body: { userId: member.id } });
    expect(reply.status).toBe(404);
  });
});
