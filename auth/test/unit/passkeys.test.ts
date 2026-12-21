// Passkeys at the API level (src/passkeys.ts), on the in-memory database, with a software
// authenticator (test/webauthn.ts) producing real ES256 attestations and assertions.
import { describe, expect, it } from 'vitest';
import { ConfigError } from '../../src/config.ts';
import { PASSKEY_NAME_MAX } from '../../src/passkeys.ts';
import { PUBLIC_URL, SECRET, memoryHarness, send, testConfig, unsignLikeFastApi, type MemoryHarness } from '../helpers.ts';
import { SoftAuthenticator, challengeCookie, cookies, type CeremonyOptions } from '../webauthn.ts';

const RP_ID = new URL(PUBLIC_URL).hostname;
const HOUR = 3600 * 1000;

function tokenOf(cookie: string): string {
  return unsignLikeFastApi(cookie.slice(cookie.indexOf('=') + 1), SECRET)!;
}

async function signedIn(h: MemoryHarness, role = 'owner') {
  const user = await h.addUser({ role });
  const reply = await h.signIn(user.email);
  expect(reply.status).toBe(200);
  return { ...user, cookie: reply.sessionCookie! };
}

async function register(h: MemoryHarness, session: string, authenticator: SoftAuthenticator, ceremony: CeremonyOptions = {}, body: Record<string, unknown> = {}) {
  const options = await send(h.handler, 'GET', '/passkey/generate-register-options', { cookie: session }, h.config);
  expect(options.status).toBe(200);
  const response = authenticator.register(options.body, ceremony);
  const reply = await send(
    h.handler,
    'POST',
    '/passkey/verify-registration',
    { cookie: cookies(session, challengeCookie(options)), body: { response, name: 'Laptop', ...body } },
    h.config,
  );
  return { options, reply };
}

async function signInWithPasskey(h: MemoryHarness, authenticator: SoftAuthenticator, ceremony: CeremonyOptions & { counter?: number } = {}) {
  const options = await send(h.handler, 'GET', '/passkey/generate-authenticate-options', {}, h.config);
  expect(options.status).toBe(200);
  const response = authenticator.authenticate(options.body, ceremony);
  return send(h.handler, 'POST', '/passkey/verify-authentication', { cookie: challengeCookie(options), body: { response } }, h.config);
}

describe('passkeys', () => {
  it('registers, lists, renames, signs in and deletes', async () => {
    const h = await memoryHarness();
    const owner = await signedIn(h);
    const authenticator = new SoftAuthenticator(PUBLIC_URL, RP_ID);

    const { options, reply } = await register(h, owner.cookie, authenticator);
    // The relying party comes from configuration; discoverable credentials and UV are required.
    expect(options.body.rp).toEqual({ id: RP_ID, name: 'OpenPhotos' });
    expect(options.body.authenticatorSelection).toMatchObject({ residentKey: 'required', userVerification: 'required' });
    expect(options.body.attestation).toBe('none');
    expect(reply.status).toBe(200);
    expect(reply.sessionCookie).toBeNull(); // registration never starts a session
    expect(reply.body).toMatchObject({ name: 'Laptop', userId: owner.id, credentialID: authenticator.id });
    const passkeyId = reply.body.id as string;
    expect(h.audits.find((a) => a.action === 'passkey.add')).toMatchObject({
      actorId: owner.id,
      target: owner.id,
      detail: { passkey_id: passkeyId, ip: '203.0.113.10' },
    });

    const listed = await send(h.handler, 'GET', '/passkey/list-user-passkeys', { cookie: owner.cookie }, h.config);
    expect(listed.status).toBe(200);
    expect(listed.body.map((p: { id: string; name: string }) => [p.id, p.name])).toEqual([[passkeyId, 'Laptop']]);

    const renamed = await send(h.handler, 'POST', '/passkey/update-passkey', { cookie: owner.cookie, body: { id: passkeyId, name: 'Work laptop' } }, h.config);
    expect(renamed.status).toBe(200);
    expect(h.audits.find((a) => a.action === 'passkey.rename')).toMatchObject({ actorId: owner.id, detail: { passkey_id: passkeyId } });
    const tooLong = await send(h.handler, 'POST', '/passkey/update-passkey', { cookie: owner.cookie, body: { id: passkeyId, name: 'x'.repeat(PASSKEY_NAME_MAX + 1) } }, h.config);
    expect(tooLong.status).toBe(400);
    expect(tooLong.body.code).toBe('INVALID_PASSKEY_NAME');

    // Sign in with the passkey alone: a normal Better Auth session, valid for FastAPI.
    const signIn = await signInWithPasskey(h, authenticator);
    expect(signIn.status).toBe(200);
    expect(signIn.body.user.id).toBe(owner.id);
    expect(signIn.sessionCookie).toMatch(/^__Host-openphotos\.session_token=/);
    expect(h.db.sessions!.some((s) => s.token === tokenOf(signIn.sessionCookie!) && s.user_id === owner.id)).toBe(true);
    expect(h.audits.filter((a) => a.action === 'auth.login.success').at(-1)).toMatchObject({ actorId: owner.id, detail: { method: 'passkey' } });
    expect(h.db.passkeys![0]!.counter).toBe(1);

    const deleted = await send(h.handler, 'POST', '/passkey/delete-passkey', { cookie: owner.cookie, body: { id: passkeyId } }, h.config);
    expect(deleted.status).toBe(200);
    expect(h.db.passkeys).toHaveLength(0);
    expect(h.audits.find((a) => a.action === 'passkey.remove')).toMatchObject({ actorId: owner.id, detail: { passkey_id: passkeyId } });
    // Deleted means deleted: it no longer signs anyone in.
    expect((await signInWithPasskey(h, authenticator)).status).toBe(401);
  });

  it('refuses a registration from another origin, for another rpID, without user verification or for another challenge', async () => {
    const h = await memoryHarness();
    const owner = await signedIn(h);
    for (const ceremony of [
      { origin: 'https://evil.example.test' },
      { rpId: 'evil.example.test' },
      { userVerified: false },
      { challenge: Buffer.from('not-the-challenge').toString('base64url') },
    ]) {
      const { reply } = await register(h, owner.cookie, new SoftAuthenticator(PUBLIC_URL, RP_ID), ceremony);
      expect({ ceremony, status: reply.status }).toEqual({ ceremony, status: 400 });
    }
    expect(h.db.passkeys).toHaveLength(0);
  });

  it('refuses a sign-in from another origin, without user verification, with a replayed challenge or a stale counter', async () => {
    const h = await memoryHarness();
    const owner = await signedIn(h);
    const authenticator = new SoftAuthenticator(PUBLIC_URL, RP_ID);
    expect((await register(h, owner.cookie, authenticator)).reply.status).toBe(200);

    expect((await signInWithPasskey(h, authenticator, { origin: 'https://evil.example.test' })).status).toBe(400);
    expect((await signInWithPasskey(h, authenticator, { userVerified: false })).status).toBe(400);

    // A challenge is single use.
    const options = await send(h.handler, 'GET', '/passkey/generate-authenticate-options', {}, h.config);
    const response = authenticator.authenticate(options.body);
    const first = await send(h.handler, 'POST', '/passkey/verify-authentication', { cookie: challengeCookie(options), body: { response } }, h.config);
    expect(first.status).toBe(200);
    const replay = await send(h.handler, 'POST', '/passkey/verify-authentication', { cookie: challengeCookie(options), body: { response } }, h.config);
    expect(replay.status).toBe(400);
    expect(replay.body.code).toBe('CHALLENGE_NOT_FOUND');

    // A cloned authenticator shows up as a counter that does not increase.
    const counter = authenticator.counter;
    expect((await signInWithPasskey(h, authenticator, { counter })).status).toBe(400);
    expect(h.audits.filter((a) => a.action === 'auth.login.failure').every((a) => a.detail?.method === 'passkey')).toBe(true);
  });

  it('refuses an unknown credential with 401', async () => {
    const h = await memoryHarness();
    const reply = await signInWithPasskey(h, new SoftAuthenticator(PUBLIC_URL, RP_ID));
    expect(reply.status).toBe(401);
    expect(h.audits.find((a) => a.action === 'auth.login.failure')).toMatchObject({ detail: { reason: 'passkey_rejected', method: 'passkey' } });
  });

  it('a disabled user cannot sign in with a passkey', async () => {
    const h = await memoryHarness();
    const owner = await signedIn(h);
    const member = await signedIn(h, 'member');
    const authenticator = new SoftAuthenticator(PUBLIC_URL, RP_ID);
    expect((await register(h, member.cookie, authenticator)).reply.status).toBe(200);
    const ban = await send(h.handler, 'POST', '/admin/ban-user', { cookie: owner.cookie, body: { userId: member.id } }, h.config);
    expect(ban.status).toBe(200);
    const reply = await signInWithPasskey(h, authenticator);
    expect(reply.status).toBe(403);
    expect(reply.body.code).toBe('BANNED_USER');
    expect(reply.sessionCookie).toBeNull();
    expect(h.audits.filter((a) => a.action === 'auth.login.failure').at(-1)).toMatchObject({ detail: { reason: 'account_disabled' } });
  });

  it('adding and removing a passkey need a fresh session; renaming does not', async () => {
    const h = await memoryHarness();
    const owner = await signedIn(h);
    const authenticator = new SoftAuthenticator(PUBLIC_URL, RP_ID);
    const { reply } = await register(h, owner.cookie, authenticator);
    const row = h.db.sessions!.find((s) => s.token === tokenOf(owner.cookie))!;
    row.created_at = new Date(Date.now() - 13 * HOUR);

    const options = await send(h.handler, 'GET', '/passkey/generate-register-options', { cookie: owner.cookie }, h.config);
    expect(options.status).toBe(403);
    const removed = await send(h.handler, 'POST', '/passkey/delete-passkey', { cookie: owner.cookie, body: { id: reply.body.id } }, h.config);
    expect(removed.status).toBe(403);
    expect(removed.body.code).toBe('SESSION_NOT_FRESH');
    const renamed = await send(h.handler, 'POST', '/passkey/update-passkey', { cookie: owner.cookie, body: { id: reply.body.id, name: 'Old' } }, h.config);
    expect(renamed.status).toBe(200);
    expect(h.db.passkeys).toHaveLength(1);
  });

  it('registration cannot start a session, and needs a signed-in user', async () => {
    const h = await memoryHarness();
    const owner = await signedIn(h);
    const { reply } = await register(h, owner.cookie, new SoftAuthenticator(PUBLIC_URL, RP_ID), {}, { createSession: true });
    expect(reply.status).toBe(400);
    expect(reply.body.code).toBe('CREATE_SESSION_NOT_ALLOWED');
    const anonymous = await send(h.handler, 'GET', '/passkey/generate-register-options', {}, h.config);
    expect(anonymous.status).toBe(401);
    const longName = await register(h, owner.cookie, new SoftAuthenticator(PUBLIC_URL, RP_ID), {}, { name: 'x'.repeat(PASSKEY_NAME_MAX + 1) });
    expect(longName.reply.status).toBe(400);
    expect(h.db.passkeys).toHaveLength(0);
  });

  it("a user cannot rename, delete or list another user's passkeys", async () => {
    const h = await memoryHarness();
    const owner = await signedIn(h);
    const member = await signedIn(h, 'member');
    const { reply } = await register(h, owner.cookie, new SoftAuthenticator(PUBLIC_URL, RP_ID));
    const id = reply.body.id as string;
    const del = await send(h.handler, 'POST', '/passkey/delete-passkey', { cookie: member.cookie, body: { id } }, h.config);
    expect(del.status).toBe(401);
    const rename = await send(h.handler, 'POST', '/passkey/update-passkey', { cookie: member.cookie, body: { id, name: 'Mine now' } }, h.config);
    expect(rename.status).toBe(401);
    const listed = await send(h.handler, 'GET', '/passkey/list-user-passkeys', { cookie: member.cookie }, h.config);
    expect(listed.body).toEqual([]);
    expect(h.db.passkeys).toHaveLength(1);
    expect(h.db.passkeys![0]!.name).toBe('Laptop');
  });

  it('keeps the CSRF rule on passkey POST routes', async () => {
    const h = await memoryHarness();
    const reply = await send(h.handler, 'POST', '/passkey/verify-authentication', { csrf: false, body: { response: {} } }, h.config);
    expect(reply.status).toBe(403);
    expect(reply.body.code).toBe('CSRF_FAILED');
  });

  it('rate-limits passkey sign-in like password sign-in', async () => {
    const h = await memoryHarness({ OPENPHOTOS_RATE_LIMIT_ENABLED: 'true' });
    const statuses: number[] = [];
    for (let i = 0; i < 6; i += 1) {
      const reply = await send(h.handler, 'POST', '/passkey/verify-authentication', { body: { response: { id: 'x' } }, ip: '198.51.100.7' }, h.config);
      statuses.push(reply.status);
    }
    expect(statuses.slice(0, 5).every((s) => s !== 429)).toBe(true);
    expect(statuses[5]).toBe(429);
  });
});

describe('passkey configuration', () => {
  it('defaults the rpID and origin to the public URL', () => {
    const config = testConfig();
    expect(config.passkeyRpId).toBe(RP_ID);
    expect(config.passkeyOrigins).toEqual([PUBLIC_URL]);
  });

  it('accepts a parent domain as rpID and refuses an unrelated one', () => {
    expect(testConfig({ OPENPHOTOS_PASSKEY_RP_ID: 'example.test' }).passkeyRpId).toBe('example.test');
    expect(() => testConfig({ OPENPHOTOS_PASSKEY_RP_ID: 'other.test' })).toThrow(ConfigError);
    // A suffix of the host that is not a parent domain does not count.
    expect(() => testConfig({ OPENPHOTOS_PASSKEY_RP_ID: 'hotos.example.test' })).toThrow(/OPENPHOTOS_PASSKEY_RP_ID/);
  });

  it('refuses plain http passkey origins in production', () => {
    expect(() =>
      testConfig({
        OPENPHOTOS_ENVIRONMENT: 'production',
        OPENPHOTOS_PASSKEY_ORIGINS: 'http://photos.example.test',
      }),
    ).toThrow(/OPENPHOTOS_PASSKEY_ORIGINS must be https/);
  });
});
