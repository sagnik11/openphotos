// End to end: the auth service and the FastAPI server running as real processes on one
// Postgres, the way compose runs them. CI job "integration" (.github/workflows/auth.yml) starts
// both and runs this file with OPENPHOTOS_E2E=1. The database must be freshly migrated.
//
//   OPENPHOTOS_E2E_AUTH_URL  auth service, e.g. http://127.0.0.1:8081
//   OPENPHOTOS_E2E_API_URL   FastAPI, e.g. http://127.0.0.1:8080
//   OPENPHOTOS_E2E_ORIGIN    the public URL both services were configured with
//   OPENPHOTOS_SETUP_TOKEN, OPENPHOTOS_TEST_DATABASE_URL
//
// FastAPI must have OPENPHOTOS_MASTER_KEY_FILE pointing at a path where key setup can write the
// key file: the libraries test runs key setup through /api/admin/keys.
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { createPool } from '../../src/db.ts';
import { CSRF_HEADER } from '../../src/guard.ts';
import { SoftAuthenticator } from '../webauthn.ts';

const enabled = process.env.OPENPHOTOS_E2E === '1';
const AUTH = process.env.OPENPHOTOS_E2E_AUTH_URL ?? 'http://127.0.0.1:8081';
const API = process.env.OPENPHOTOS_E2E_API_URL ?? 'http://127.0.0.1:8080';
const ORIGIN = process.env.OPENPHOTOS_E2E_ORIGIN ?? 'http://localhost:5173';
const SETUP_TOKEN = process.env.OPENPHOTOS_SETUP_TOKEN ?? '';
const COOKIE = '__Host-openphotos.session_token';
const PASSWORD = 'lantern-orchard-copper-91';

async function auth(method: string, path: string, body?: unknown, cookie?: string) {
  const headers: Record<string, string> = { origin: ORIGIN, [CSRF_HEADER]: '1' };
  if (body !== undefined) headers['content-type'] = 'application/json';
  if (cookie) headers.cookie = cookie;
  const response = await fetch(`${AUTH}/api/auth${path}`, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  const text = await response.text();
  const all = response.headers.getSetCookie();
  const set = all.find((c) => c.startsWith(`${COOKIE}=`));
  const challenge = all.find((c) => c.split('=')[0]!.endsWith('.better-auth-passkey'));
  return {
    status: response.status,
    body: text ? JSON.parse(text) : null,
    cookie: set ? set.split(';')[0]! : null,
    challenge: challenge ? challenge.split(';')[0]! : null,
  };
}

async function api(method: string, path: string, cookie?: string | null, headers: Record<string, string> = {}, body?: unknown) {
  const all: Record<string, string> = { ...(cookie ? { cookie } : {}), ...headers };
  if (body !== undefined) all['content-type'] = 'application/json';
  const response = await fetch(`${API}${path}`, { method, headers: all, body: body === undefined ? undefined : JSON.stringify(body) });
  const text = await response.text();
  return { status: response.status, body: text ? JSON.parse(text) : null };
}

/** The 12 five-character groups of a recovery kit string (server: openphotos.keys.kit.kit_groups). */
function kitGroups(kit: string): string[] {
  const body = kit.replace(/[\s-]/g, '').toUpperCase().replace(/^OPK1/, '');
  return Array.from({ length: 12 }, (_, i) => body.slice(i * 5, i * 5 + 5));
}

function tamper(cookie: string): string {
  const eq = cookie.indexOf('=');
  return `${cookie.slice(0, eq + 1)}${cookie[eq + 1] === 'A' ? 'B' : 'A'}${cookie.slice(eq + 2)}`;
}

describe.skipIf(!enabled)('auth service + FastAPI on one database', () => {
  const pool = createPool(process.env.OPENPHOTOS_TEST_DATABASE_URL ?? '');
  let owner: string;
  let ownerId: string;
  let member: string;
  let memberId: string;

  function must(ok: boolean, what: string, reply: unknown): void {
    if (!ok) throw new Error(`${what} failed: ${JSON.stringify(reply)}`);
  }

  beforeAll(async () => {
    const status = await auth('GET', '/setup/status');
    must(status.body?.needsSetup === true, 'the database must be fresh; setup status', status);
    const setup = await auth('POST', '/setup', { setupToken: SETUP_TOKEN, email: 'owner@example.test', name: 'Olive Owner', password: PASSWORD });
    must(setup.status === 201, 'setup', setup);
    owner = setup.cookie!;
    ownerId = setup.body.user.id;
    const invite = await auth('POST', '/invite/create', { role: 'member' }, owner);
    must(invite.status === 201, 'invite', invite);
    const accepted = await auth('POST', '/invite/accept', {
      token: invite.body.token,
      email: 'member@example.test',
      name: 'Maya Member',
      password: PASSWORD,
      acknowledgeOperatorAccess: true,
    });
    must(accepted.status === 201, 'invite acceptance', accepted);
    member = accepted.cookie!;
    memberId = accepted.body.user.id;
  });

  afterAll(async () => {
    await pool.end();
  });

  it('the auth cookie signs the owner in to FastAPI', async () => {
    const me = await api('GET', '/api/me', owner);
    expect(me.status).toBe(200);
    expect(me.body).toMatchObject({ id: ownerId, role: 'owner', email: 'owner@example.test' });
    expect(me.body.libraryId).toBeTruthy();
  });

  it('a password sign-in through the auth service works for FastAPI too', async () => {
    const signIn = await auth('POST', '/sign-in/email', { email: 'owner@example.test', password: PASSWORD });
    expect(signIn.status).toBe(200);
    expect((await api('GET', '/api/me', signIn.cookie)).status).toBe(200);
  });

  it('a passkey sign-in through the auth service works for FastAPI too', async () => {
    const authenticator = new SoftAuthenticator(ORIGIN, new URL(ORIGIN).hostname);
    const options = await auth('GET', '/passkey/generate-register-options', undefined, owner);
    expect(options.status).toBe(200);
    const added = await auth('POST', '/passkey/verify-registration', { response: authenticator.register(options.body), name: 'CI' }, `${owner}; ${options.challenge}`);
    expect(added.status).toBe(200);
    const challenge = await auth('GET', '/passkey/generate-authenticate-options');
    const signIn = await auth('POST', '/passkey/verify-authentication', { response: authenticator.authenticate(challenge.body) }, challenge.challenge!);
    expect(signIn.status).toBe(200);
    const me = await api('GET', '/api/me', signIn.cookie);
    expect(me.status).toBe(200);
    expect(me.body.id).toBe(ownerId);
  });

  it('the owner reads the audit log the auth service wrote', async () => {
    const log = await api('GET', '/api/admin/audit-log', owner);
    expect(log.status).toBe(200);
    const actions = log.body.map((e: { action: string }) => e.action);
    expect(actions).toEqual(expect.arrayContaining(['setup.complete', 'invite.create', 'invite.accept', 'auth.login.success', 'passkey.add']));
  });

  it('a member on an owner route is forbidden', async () => {
    expect((await api('GET', '/api/me', member)).status).toBe(200);
    const log = await api('GET', '/api/admin/audit-log', member);
    expect(log.status).toBe(403);
    expect(log.body.detail.code).toBe('forbidden');
  });

  it('FastAPI creates each library, with its key once keys are set up', async () => {
    const libraries = async () => {
      const result = await pool.query<{ owner: string; keyed: boolean }>(
        'SELECT l.owner_id::text AS owner, EXISTS (SELECT 1 FROM library_keys k WHERE k.library_id = l.id) AS keyed FROM libraries l',
      );
      return Object.fromEntries(result.rows.map((r) => [r.owner, r.keyed]));
    };
    // The auth service created only the users; their first /api/me creates the libraries (here or
    // in an earlier test), without keys because key setup has not run yet.
    expect((await api('GET', '/api/me', owner)).status).toBe(200);
    expect((await api('GET', '/api/me', member)).status).toBe(200);
    expect(await libraries()).toEqual({ [ownerId]: false, [memberId]: false });

    // The owner-only key routes work with the Better Auth session and keep the CSRF rule.
    const csrf = { [CSRF_HEADER]: '1' };
    const check = { sha256: ['a'.repeat(64)] };
    // Uploads need finished key setup.
    expect((await api('POST', '/api/uploads/check', owner, csrf, check)).body.detail.code).toBe('setup_incomplete');
    expect((await api('POST', '/api/admin/keys/setup', member, csrf)).status).toBe(403);
    expect((await api('POST', '/api/admin/keys/setup', owner)).body.detail.code).toBe('csrf_failed');
    const setup = await api('POST', '/api/admin/keys/setup', owner, csrf);
    expect(setup.status).toBe(201);
    const groups = kitGroups(setup.body.kit);
    const [a, b] = setup.body.challenge.groups as [number, number];
    const confirm = await api('POST', '/api/admin/keys/confirm', owner, csrf, { groups: [groups[a - 1], groups[b - 1]] });
    expect(confirm.status).toBe(200);
    expect(confirm.body.status).toBe('ready');
    expect(await libraries()).toEqual({ [ownerId]: true, [memberId]: true });

    // Someone who joins after setup gets their library and its key in one transaction.
    const invite = await auth('POST', '/invite/create', { role: 'member' }, owner);
    const late = await auth('POST', '/invite/accept', {
      token: invite.body.token,
      email: 'late@example.test',
      name: 'Lena Late',
      password: PASSWORD,
      acknowledgeOperatorAccess: true,
    });
    expect(late.status).toBe(201);
    expect(Object.keys(await libraries())).not.toContain(late.body.user.id);
    // Their first request is an upload call (no /api/me before it): the library is created there.
    const checked = await api('POST', '/api/uploads/check', late.cookie, csrf, check);
    expect(checked.status).toBe(200);
    expect(checked.body).toEqual({ known: {} });
    const after = await libraries();
    expect(after[late.body.user.id]).toBe(true);
    expect(Object.values(after).every(Boolean)).toBe(true);
    expect((await api('GET', '/api/uploads', late.cookie)).status).toBe(200);
    expect((await api('GET', '/api/me', late.cookie)).status).toBe(200);
  });

  it('a tampered cookie is refused', async () => {
    expect((await api('GET', '/api/me', tamper(owner))).status).toBe(401);
    expect((await api('GET', '/api/me', null)).status).toBe(401);
  });

  it('FastAPI keeps its CSRF rule', async () => {
    const response = await api('POST', '/api/me', owner);
    expect(response.status).toBe(403);
    expect(response.body.detail.code).toBe('csrf_failed');
  });

  it('an expired session is refused', async () => {
    const signIn = await auth('POST', '/sign-in/email', { email: 'member@example.test', password: PASSWORD });
    const token = decodeURIComponent(signIn.cookie!.split('=')[1]!).split('.')[0];
    await pool.query("UPDATE sessions SET expires_at = now() - interval '1 second' WHERE token = $1", [token]);
    expect((await api('GET', '/api/me', signIn.cookie)).status).toBe(401);
  });

  it('a session past the absolute lifetime is refused', async () => {
    const signIn = await auth('POST', '/sign-in/email', { email: 'member@example.test', password: PASSWORD });
    const token = decodeURIComponent(signIn.cookie!.split('=')[1]!).split('.')[0];
    await pool.query("UPDATE sessions SET created_at = now() - interval '91 days' WHERE token = $1", [token]);
    expect((await api('GET', '/api/me', signIn.cookie)).status).toBe(401);
  });

  it('a disabled user is refused, even if a session row were left behind', async () => {
    const extra = await auth('POST', '/sign-in/email', { email: 'member@example.test', password: PASSWORD });
    expect((await api('GET', '/api/me', extra.cookie)).status).toBe(200);
    // Belt and braces: FastAPI checks users.banned itself, not only that the session exists.
    await pool.query('UPDATE users SET banned = true WHERE id = $1', [memberId]);
    expect((await api('GET', '/api/me', extra.cookie)).status).toBe(401);
    await pool.query('UPDATE users SET banned = false WHERE id = $1', [memberId]);
    expect((await api('GET', '/api/me', extra.cookie)).status).toBe(200);

    // The real path: the owner disables the member through the auth service.
    const ban = await auth('POST', '/admin/ban-user', { userId: memberId }, owner);
    expect(ban.status).toBe(200);
    expect((await api('GET', '/api/me', extra.cookie)).status).toBe(401);
    expect((await api('GET', '/api/me', member)).status).toBe(401);
  });

  it('signing out ends the session for FastAPI', async () => {
    const signIn = await auth('POST', '/sign-in/email', { email: 'owner@example.test', password: PASSWORD });
    expect((await api('GET', '/api/me', signIn.cookie)).status).toBe(200);
    expect((await auth('POST', '/sign-out', {}, signIn.cookie!)).status).toBe(200);
    expect((await api('GET', '/api/me', signIn.cookie)).status).toBe(401);
  });
});
