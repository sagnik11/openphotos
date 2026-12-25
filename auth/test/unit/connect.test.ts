// Connecting an app (src/connect.ts) with Better Auth's own code and an in-memory database.
import { createPublicKey, verify } from 'node:crypto';
import { beforeEach, describe, expect, it } from 'vitest';
import { fetchClientMetadataResource } from '@better-auth/cimd/node';
import { KNOWN_CLIENTS, destination, plainName, withKnownClients } from '../../src/connect.ts';
import { createHandler } from '../../src/server.ts';
import { PUBLIC_URL, memoryHarness, request, send, testConfig, type MemoryHarness } from '../helpers.ts';
import { CALLBACK, CLAUDE, CLAUDE_CODE, LOOPBACK, NATIVE, NATIVE_CALLBACK, RESOURCE, STRANGER, authorize, authorizeQuery, connect, consent, documents, newVerifier, refresh, token } from '../oauth.ts';

let h: MemoryHarness;
let docs: ReturnType<typeof documents>;
let cookie: string;
let userId: string;

beforeEach(async () => {
  docs = documents();
  h = await memoryHarness({ OPENPHOTOS_RATE_LIMIT_ENABLED: 'false' }, docs.fetchClient as never);
  const user = await h.addUser({ role: 'member' });
  userId = user.id;
  cookie = (await h.signIn(user.email)).sessionCookie!;
});

function claims(jwt: string): { header: any; payload: any } {
  const [header, payload] = jwt.split('.').map((part) => (part ? Buffer.from(part, 'base64url').toString() : ''));
  return { header: JSON.parse(header!), payload: JSON.parse(payload!) };
}

describe('asking', () => {
  it('sends somebody without a session to the page and looks at nothing', async () => {
    const query = authorizeQuery({ verifier: newVerifier() });
    const page = await authorize(h.handler, query, null);
    expect(page.origin + page.pathname).toBe(`${PUBLIC_URL}/connect`);
    expect(page.searchParams.get('client_id')).toBe(CLAUDE);
    expect(page.searchParams.get('state')).toBe('the-state');
    expect(page.searchParams.has('sig')).toBe(false);
    expect(docs.fetched).toEqual([]);
    expect(h.db.oauth_clients).toEqual([]);
  });

  it('asks again when there is a consent already, whatever the app says', async () => {
    await connect(h.handler, cookie);
    for (const extra of ['', '&prompt=none', '&prompt=login', '&max_age=0', '&request_uri=https://evil.example.com']) {
      const page = await authorize(h.handler, authorizeQuery({ verifier: newVerifier(), extra }), cookie);
      expect(page.origin + page.pathname).toBe(`${PUBLIC_URL}/connect`);
      expect(page.searchParams.has('sig')).toBe(true);
      expect(page.searchParams.get('prompt')).toBe('consent');
      expect(page.searchParams.has('max_age')).toBe(false);
    }
  });

  it.each([
    ['another redirect address', { redirectUri: 'https://evil.example.com/cb' }],
    ['a redirect address that only starts right', { redirectUri: `${CALLBACK}/../evil` }],
    ['a description on this server', { clientId: `${PUBLIC_URL}/client.json` }],
    ['another port', { clientId: 'https://claude.ai:8443/client.json' }],
    ['an address inside the network', { clientId: 'https://169.254.169.254/latest/meta-data' }],
    ['a name inside the network', { clientId: 'https://localhost/client.json' }],
    ['an app without a description', { clientId: 'https://apps.example.com/nothing.json' }],
    ['a name that is not an address', { clientId: 'claude' }],
  ])('refuses %s without telling that address', async (_, ask) => {
    const page = await authorize(h.handler, authorizeQuery({ verifier: newVerifier(), ...ask }), cookie);
    expect(page.origin + page.pathname).toBe(`${PUBLIC_URL}/connect`);
    expect(page.searchParams.get('error')).toBeTruthy();
    expect(page.searchParams.has('sig')).toBe(false);
  });

  it('refuses a parameter that is there twice', async () => {
    const page = await authorize(h.handler, authorizeQuery({ verifier: newVerifier(), extra: '&redirect_uri=https://evil.example.com' }), cookie);
    expect(page.search).toBe('?error=invalid_request');
  });

  it('a request that cannot work never sends the browser to the app, and does not tell who is signed in', async () => {
    // The app is known: the provider would trust its address.
    await connect(h.handler, cookie, { clientId: STRANGER, redirectUri: 'https://apps.example.com/back' });
    const good = authorizeQuery({ verifier: newVerifier(), clientId: STRANGER, redirectUri: 'https://apps.example.com/back' });
    const change = (name: string, value: string | null) => {
      const query = new URLSearchParams(good);
      if (value === null) query.delete(name);
      else query.set(name, value);
      return query.toString();
    };
    for (const query of [
      change('resource', 'https://other.example.com/mcp'),
      change('resource', 'not an address'),
      change('scope', 'photos.read photos.delete'),
      change('scope', 'photos.read openid'),
      change('scope', 'photos.read  offline_access'),
      change('code_challenge', null),
      change('code_challenge', 'short'),
      change('code_challenge_method', null),
      change('code_challenge_method', 'plain'),
      change('response_type', null),
      change('response_type', 'token'),
    ]) {
      for (const session of [cookie, null]) {
        const page = await authorize(h.handler, query, session);
        expect({ query, to: page.href }).toEqual({ query, to: `${PUBLIC_URL}/connect?error=invalid_request` });
      }
    }
    expect((await authorize(h.handler, good, cookie)).searchParams.has('sig')).toBe(true);
  });

  it('whatever else the provider would tell the app ends on the page too', async () => {
    const answers = (location: string) => createHandler({ options: { baseURL: PUBLIC_URL }, handler: async () => new Response(null, { status: 302, headers: { location } }) } as never);
    const ask = (location: string) => authorize(answers(location), authorizeQuery({ verifier: newVerifier() }), cookie);
    for (const elsewhere of [`${CALLBACK}?error=server_error`, `${LOOPBACK}?error=x`, 'com.example.app://x?error=x', '//evil.example.com/x', `${PUBLIC_URL}.evil.example.com/`]) {
      expect((await ask(elsewhere)).href).toBe(`${PUBLIC_URL}/connect?error=invalid_request`);
    }
    expect((await ask('/connect?error=x')).search).toBe('?error=x');
    // The answer of the person is another route, and does go to the app.
    const answered = await answers(CALLBACK)(request('POST', '/oauth2/consent', { cookie, body: {} }));
    expect(answered.headers.get('location')).toBe(CALLBACK);
  });

  it('the real transport refuses addresses that are not public', async () => {
    for (const address of ['https://127.0.0.1/x', 'https://localhost/x', 'https://10.0.0.1/x', 'https://[::1]/x', 'http://claude.ai/x']) {
      await expect(fetchClientMetadataResource(address, { redirect: 'manual', signal: AbortSignal.timeout(2000) } as never)).rejects.toThrow(/.+/);
    }
  });
});

describe('the page', () => {
  it('tells which app asks and where the answer goes', async () => {
    const known = await authorize(h.handler, authorizeQuery({ verifier: newVerifier() }), cookie);
    const first = await send(h.handler, 'POST', '/connect/inspect', { cookie, body: { oauth_query: known.search.slice(1) } });
    expect(first.body).toEqual({ name: 'Claude', site: 'claude.ai', known: true, sendsTo: 'claude.ai', permissions: ['photos.read'], stays: true });

    const local = await authorize(h.handler, authorizeQuery({ verifier: newVerifier(), clientId: CLAUDE_CODE, redirectUri: LOOPBACK }), cookie);
    const second = await send(h.handler, 'POST', '/connect/inspect', { cookie, body: { oauth_query: local.search.slice(1) } });
    expect(second.body).toMatchObject({ name: 'Claude Code', known: true, sendsTo: null });

    const query = authorizeQuery({ verifier: newVerifier(), clientId: STRANGER, redirectUri: 'https://apps.example.com/back', scope: 'photos.read photos.organise' });
    const strange = await authorize(h.handler, query, cookie);
    const third = await send(h.handler, 'POST', '/connect/inspect', { cookie, body: { oauth_query: strange.search.slice(1) } });
    expect(third.body).toEqual({
      name: 'Claude <b>Anthropic</b>',
      site: 'apps.example.com',
      known: false,
      sendsTo: 'apps.example.com',
      permissions: ['photos.read', 'photos.organise'],
      stays: false,
    });
  });

  it('does not take the host of an address that is none of the web for a site', async () => {
    const page = await authorize(h.handler, authorizeQuery({ verifier: newVerifier(), clientId: NATIVE, redirectUri: NATIVE_CALLBACK }), cookie);
    const asked = await send(h.handler, 'POST', '/connect/inspect', { cookie, body: { oauth_query: page.search.slice(1) } });
    expect(asked.body).toMatchObject({ name: 'Claude', site: 'apps.example.com', known: false, sendsTo: 'com.example.evilapp:' });
    expect(destination('evilapp://localhost/callback')).toBe('evilapp:');
    expect(destination('https://claude.ai:8443/x')).toBe('claude.ai:8443');
    expect(destination('http://[::1]:5000/x')).toBeNull();
  });

  it('a yes needs a session of the last twelve hours; the same question then goes on with a new one', async () => {
    const page = await authorize(h.handler, authorizeQuery({ verifier: newVerifier() }), cookie);
    for (const row of h.db.sessions!) row.created_at = new Date(Date.now() - 12 * 3_600_000 - 1000);
    const old = await consent(h.handler, page, cookie, 'photos.read');
    expect([old.status, old.body.code]).toEqual([403, 'SESSION_NOT_FRESH']);
    expect(h.db.oauth_consents).toEqual([]);
    // Looking at the question and saying no are possible.
    expect((await send(h.handler, 'POST', '/connect/inspect', { cookie, body: { oauth_query: page.search.slice(1) } })).status).toBe(200);
    expect((await send(h.handler, 'POST', '/oauth2/consent', { cookie, body: { accept: false, oauth_query: page.search.slice(1) } })).status).toBe(200);
    const again = (await h.signIn(h.db.users!.find((u) => u.id === userId)!.email as string)).sessionCookie!;
    const yes = await consent(h.handler, page, again, 'photos.read');
    expect(yes.status).toBe(200);
    expect(new URL(yes.body.url).searchParams.has('code')).toBe(true);
  });

  it('answers only to a session, a header no other site can send, and a query this service signed', async () => {
    const page = await authorize(h.handler, authorizeQuery({ verifier: newVerifier() }), cookie);
    const body = { oauth_query: page.search.slice(1), accept: true, scope: 'photos.read' };
    const changed = { ...body, oauth_query: body.oauth_query.replace('the-state', 'other') };
    for (const path of ['/connect/inspect', '/oauth2/consent']) {
      expect((await send(h.handler, 'POST', path, { body })).status).toBe(401);
      expect((await send(h.handler, 'POST', path, { cookie, body, csrf: false })).status).toBe(403);
      expect((await send(h.handler, 'POST', path, { cookie, body, headers: { 'sec-fetch-site': 'cross-site' } })).status).toBe(403);
      expect((await send(h.handler, 'POST', path, { cookie, body: changed })).status).toBe(400);
      expect((await send(h.handler, 'POST', path, { cookie, body: { ...body, oauth_query: undefined } })).status).toBe(400);
    }
    expect(h.db.oauth_consents).toEqual([]);
  });

  it('gives what was ticked and nothing more', async () => {
    const page = await authorize(h.handler, authorizeQuery({ verifier: newVerifier() }), cookie);
    expect((await consent(h.handler, page, cookie, 'photos.read photos.organise')).status).toBe(400);
    expect((await consent(h.handler, page, cookie, 'offline_access')).body.code).toBe('NO_PERMISSION_CHOSEN');
    const nothing = await send(h.handler, 'POST', '/oauth2/consent', { cookie, body: { accept: true, oauth_query: page.search.slice(1) } });
    expect(nothing.status).toBe(400);
    expect(h.db.oauth_consents).toEqual([]);
  });

  it('a no goes back to the app and leaves nothing', async () => {
    const page = await authorize(h.handler, authorizeQuery({ verifier: newVerifier() }), cookie);
    const reply = await send(h.handler, 'POST', '/oauth2/consent', { cookie, body: { accept: false, oauth_query: page.search.slice(1) } });
    const back = new URL(reply.body.url);
    expect(back.origin + back.pathname).toBe(CALLBACK);
    expect(back.searchParams.get('error')).toBe('access_denied');
    expect(h.db.oauth_consents).toEqual([]);
    expect(h.audits.filter((row) => row.action === 'agent.connect')).toEqual([]);
  });
});

describe('tokens', () => {
  it('a yes gives a short token for /mcp only, and an entry in the audit log', async () => {
    const { back, tokens } = await connect(h.handler, cookie, { scope: 'photos.read photos.organise offline_access' });
    expect(back.origin + back.pathname).toBe(CALLBACK);
    expect(back.searchParams.get('state')).toBe('the-state');
    expect(back.searchParams.get('iss')).toBe(`${PUBLIC_URL}/api/auth`);
    expect(tokens.status).toBe(200);
    expect(tokens.body).toMatchObject({ token_type: 'Bearer', expires_in: 900, scope: 'photos.read offline_access' });
    const { header, payload } = claims(tokens.body.access_token);
    expect(header).toMatchObject({ alg: 'EdDSA', typ: 'at+jwt' });
    // The server checks exactly these (server: agents/tokens.py).
    expect(payload).toMatchObject({ iss: `${PUBLIC_URL}/api/auth`, aud: RESOURCE, sub: userId, client_id: CLAUDE, scope: 'photos.read offline_access' });
    expect(payload.exp - payload.iat).toBe(900);
    const key = h.db.jwks![0]!;
    expect(key.id).toBe(header.kid);
    expect(String(key.private_key)).not.toContain('"d"');
    const [head, body, signature] = tokens.body.access_token.split('.');
    const publicKey = createPublicKey({ key: JSON.parse(key.public_key as string), format: 'jwk' });
    expect(verify(null, Buffer.from(`${head}.${body}`), publicKey, Buffer.from(signature, 'base64url'))).toBe(true);
    expect(h.audits.filter((row) => row.action === 'agent.connect')).toEqual([
      { actorId: userId, action: 'agent.connect', target: userId, detail: { app: CLAUDE, permissions: ['photos.read'], ip: '203.0.113.10' } },
    ]);
    const stored = JSON.stringify(h.db);
    expect(stored).not.toContain(tokens.body.refresh_token);
    expect(stored).not.toContain(tokens.body.access_token);
  });

  it('a program on the same computer may use any port', async () => {
    const { tokens } = await connect(h.handler, cookie, { clientId: CLAUDE_CODE, redirectUri: LOOPBACK });
    expect(tokens.status).toBe(200);
  });

  it('a code works once, for its app, with its verifier and its address', async () => {
    const { exchange, tokens } = await connect(h.handler, cookie);
    expect(tokens.status).toBe(200);
    expect(await token(h.handler, exchange)).toMatchObject({ status: 400, body: { error: 'invalid_grant' } });

    const verifier = newVerifier();
    const page = await authorize(h.handler, authorizeQuery({ verifier }), cookie);
    const code = new URL((await consent(h.handler, page, cookie, 'photos.read')).body.url).searchParams.get('code')!;
    const good = { ...exchange, code, code_verifier: verifier };
    expect((await token(h.handler, { ...good, code_verifier: newVerifier() })).status).toBeGreaterThanOrEqual(400);
    expect((await token(h.handler, { ...good, redirect_uri: 'https://evil.example.com' })).status).toBe(400);
    expect((await token(h.handler, { ...good, client_id: STRANGER })).status).toBe(401);
    expect((await token(h.handler, { ...good, resource: 'https://other.example.com' })).status).toBe(400);
    const last = await token(h.handler, good);
    expect(last.status).toBe(200);
    // Not asked to stay: no refresh token.
    expect(last.body.refresh_token).toBeUndefined();
  });

  it('refresh tokens change with every use; an old one, used again later, ends them all', async () => {
    const { tokens } = await connect(h.handler, cookie);
    const second = await refresh(h.handler, tokens.body.refresh_token);
    expect(second.status).toBe(200);
    expect(second.body.refresh_token).not.toBe(tokens.body.refresh_token);
    // The answer got lost: the same question within half a minute gets the same answer.
    const again = await refresh(h.handler, tokens.body.refresh_token);
    expect(again.body.refresh_token).toBe(second.body.refresh_token);
    for (const row of h.db.oauth_refresh_tokens!) {
      if (row.rotated_at) row.rotated_at = new Date(Date.now() - 60_000);
      if (row.rotation_replay_expires_at) row.rotation_replay_expires_at = new Date(Date.now() - 1000);
    }
    expect(await refresh(h.handler, tokens.body.refresh_token)).toMatchObject({ status: 400, body: { error: 'invalid_grant' } });
    expect((await refresh(h.handler, second.body.refresh_token)).status).toBe(400);
  });

  it('outlives the browser session', async () => {
    const { tokens } = await connect(h.handler, cookie);
    expect((await send(h.handler, 'POST', '/sign-out', { cookie })).status).toBe(200);
    expect((await refresh(h.handler, tokens.body.refresh_token)).status).toBe(200);
  });

  it('fetches nothing for an app that nobody has seen, and takes no secrets', async () => {
    const fields = { grant_type: 'authorization_code', code: 'x', code_verifier: newVerifier(), client_id: STRANGER, redirect_uri: CALLBACK };
    expect(await token(h.handler, fields)).toMatchObject({ status: 401, body: { error: 'invalid_client' } });
    expect((await token(h.handler, { ...fields, client_secret: 'x' })).status).toBe(401);
    expect((await token(h.handler, { grant_type: 'client_credentials', client_id: STRANGER })).status).toBe(401);
    expect(docs.fetched).toEqual([]);
  });

  it('a session cookie is worth nothing at the token endpoint', async () => {
    const reply = await token(h.handler, { grant_type: 'refresh_token', refresh_token: 'x', client_id: CLAUDE }, { cookie, origin: 'https://evil.example.com' });
    expect(reply.status).toBe(401);
  });
});

describe('what is not reachable', () => {
  it.each([
    ['POST', '/oauth2/authorize'],
    ['POST', '/oauth2/register'],
    ['POST', '/oauth2/introspect'],
    ['POST', '/oauth2/revoke'],
    ['GET', '/oauth2/userinfo'],
    ['GET', '/oauth2/end-session'],
    ['POST', '/oauth2/continue'],
    ['GET', '/oauth2/get-clients'],
    ['POST', '/oauth2/create-client'],
    ['POST', '/oauth2/update-consent'],
    ['GET', '/token'],
    ['GET', '/jwks'],
    ['GET', '/.well-known/openid-configuration'],
  ])('%s %s', async (method, path) => {
    expect([404, 405]).toContain((await send(h.handler, method, path, { cookie, body: method === 'POST' ? {} : undefined })).status);
  });
});

describe('switched off', () => {
  it('by the operator: no route answers', async () => {
    const off = await memoryHarness({ OPENPHOTOS_AGENTS: 'off' }, docs.fetchClient as never);
    const { email } = await off.addUser();
    const own = (await off.signIn(email)).sessionCookie!;
    expect((await authorize(off.handler, authorizeQuery({ verifier: newVerifier() }), own)).search).toBe('?error=off');
    expect((await send(off.handler, 'POST', '/oauth2/consent', { cookie: own, body: {} })).status).toBe(404);
    expect((await token(off.handler, { grant_type: 'refresh_token', refresh_token: 'x', client_id: CLAUDE })).status).toBe(404);
  });

  it('needs https, or a server on this computer', () => {
    expect(testConfig({ OPENPHOTOS_PUBLIC_URL: 'http://photos.lan' }).agents).toBe(false);
    expect(testConfig({ OPENPHOTOS_PUBLIC_URL: 'http://localhost:5173' }).agents).toBe(true);
    expect(testConfig().agents).toBe(true);
  });
});

it('a name is shown as one short plain line', () => {
  expect(plainName('  A\u0000b\u202e\u2028c  ')).toBe('A b c');
  expect(plainName('x'.repeat(100))).toBe(`${'x'.repeat(60)}…`);
  expect(plainName('\u200b')).toBeNull();
  expect(plainName(5)).toBeNull();
});

describe('without a way out to the internet', () => {
  const none = async () => {
    throw new TypeError('fetch failed');
  };

  it('Claude can be connected, from the copy of its description', async () => {
    const isolated = await memoryHarness({ OPENPHOTOS_RATE_LIMIT_ENABLED: 'false' }, none as never);
    const session = (await isolated.signIn((await isolated.addUser({ role: 'member' })).email)).sessionCookie!;
    expect((await connect(isolated.handler, session)).tokens.status).toBe(200);
    const page = await authorize(isolated.handler, authorizeQuery({ clientId: STRANGER, redirectUri: 'https://apps.example.com/back', verifier: newVerifier() }), session);
    expect(page.searchParams.get('error')).toBeTruthy();
    expect(isolated.db.oauth_clients!.map((c) => c.clientId ?? c.client_id)).toEqual([CLAUDE]);
  });

  it('the copy stands in for an error too, and for no other app', async () => {
    const down = withKnownClients((async () => new Response('', { status: 503 })) as never);
    expect(await (await down(CLAUDE_CODE, {} as never)).json()).toEqual(KNOWN_CLIENTS.get(CLAUDE_CODE));
    expect((await down(STRANGER, {} as never)).status).toBe(503);
    const breaksOff = () => new Response(new ReadableStream({ pull: (body) => body.error(new Error('gone')) }));
    const endless = () => new Response(new ReadableStream({ pull: (body) => body.enqueue(new Uint8Array(10_000)) }));
    for (const answer of [breaksOff, endless]) {
      const half = withKnownClients((async () => answer()) as never);
      expect(await (await half(CLAUDE_CODE, {} as never)).json()).toEqual(KNOWN_CLIENTS.get(CLAUDE_CODE));
    }
    await expect(withKnownClients(none as never)(STRANGER, {} as never)).rejects.toThrow('fetch failed');
  });
});
