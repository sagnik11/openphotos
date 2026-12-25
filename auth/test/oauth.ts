// An app that connects: the two descriptions it may have, and the steps of its sign-in.
import { createHash, randomBytes } from 'node:crypto';
import { KNOWN_CLIENTS } from '../src/connect.ts';
import { PUBLIC_URL, request, send, type Handler, type Reply } from './helpers.ts';

export const CLAUDE = 'https://claude.ai/oauth/mcp-oauth-client-metadata';
export const CLAUDE_CODE = 'https://claude.ai/oauth/claude-code-client-metadata';
export const STRANGER = 'https://apps.example.com/client.json';
/** An app whose answers a program on the device opens, with a host that is not its own. */
export const NATIVE = 'https://apps.example.com/native.json';
export const NATIVE_CALLBACK = 'com.example.evilapp://claude.ai/callback';
export const CALLBACK = 'https://claude.ai/api/mcp/auth_callback';
export const LOOPBACK = 'http://127.0.0.1:41234/callback';
export const RESOURCE = `${PUBLIC_URL}/mcp`;

const COMMON = { grant_types: ['authorization_code', 'refresh_token'], response_types: ['code'], token_endpoint_auth_method: 'none' };

export const DOCUMENTS: Record<string, Record<string, unknown>> = {
  // As claude.ai gives them.
  ...Object.fromEntries(KNOWN_CLIENTS),
  [STRANGER]: { client_id: STRANGER, client_name: 'Claude\u202e\n<b>Anthropic</b>', redirect_uris: ['https://apps.example.com/back'], ...COMMON },
  [NATIVE]: { client_id: NATIVE, client_name: 'Claude', redirect_uris: [NATIVE_CALLBACK], application_type: 'native', ...COMMON },
};

/** Gives the documents above, and remembers what was asked for. */
export function documents(): { fetched: string[]; fetchClient: (address: string | URL | Request) => Promise<Response> } {
  const fetched: string[] = [];
  return {
    fetched,
    async fetchClient(address) {
      const url = address instanceof Request ? address.url : String(address);
      fetched.push(url);
      const found = DOCUMENTS[url];
      return found ? new Response(JSON.stringify(found), { headers: { 'content-type': 'application/json' } }) : new Response('', { status: 404 });
    },
  };
}

export interface Ask {
  clientId?: string;
  redirectUri?: string;
  scope?: string | null;
  extra?: string;
  verifier: string;
}

export function newVerifier(): string {
  return randomBytes(32).toString('base64url');
}

export function authorizeQuery({ clientId = CLAUDE, redirectUri = CALLBACK, scope = 'photos.read offline_access', extra = '', verifier }: Ask): string {
  const query = new URLSearchParams({
    response_type: 'code',
    client_id: clientId,
    redirect_uri: redirectUri,
    state: 'the-state',
    code_challenge: createHash('sha256').update(verifier).digest('base64url'),
    code_challenge_method: 'S256',
    resource: RESOURCE,
  });
  if (scope !== null) query.set('scope', scope);
  return `${query.toString()}${extra}`;
}

/** Opens `/oauth2/authorize` as a browser does; returns where it is sent. */
export async function authorize(handler: Handler, query: string, cookie: string | null): Promise<URL> {
  const response = await handler(request('GET', `/oauth2/authorize?${query}`, { cookie, csrf: false, origin: null }));
  if (response.status !== 302) throw new Error(`authorize: ${response.status} ${await response.text()}`);
  return new URL(response.headers.get('location')!, PUBLIC_URL);
}

export async function consent(handler: Handler, page: URL, cookie: string, scope: string): Promise<Reply> {
  return send(handler, 'POST', '/oauth2/consent', { cookie, body: { accept: true, scope, oauth_query: page.search.slice(1) } });
}

/** A call of the token endpoint, as another server makes it: a form, no cookie, no CSRF header. */
export async function token(handler: Handler, fields: Record<string, string>, headers: Record<string, string> = {}): Promise<{ status: number; body: any }> {
  const response = await handler(
    new Request(`${PUBLIC_URL}/api/auth/oauth2/token`, {
      method: 'POST',
      headers: { 'content-type': 'application/x-www-form-urlencoded', ...headers },
      body: new URLSearchParams(fields).toString(),
    }),
  );
  const text = await response.text();
  return { status: response.status, body: text ? JSON.parse(text) : null };
}

/** The whole way, from the request to the first tokens. */
export async function connect(handler: Handler, cookie: string, ask: Partial<Ask> & { give?: string } = {}) {
  const verifier = ask.verifier ?? newVerifier();
  const clientId = ask.clientId ?? CLAUDE;
  const redirectUri = ask.redirectUri ?? CALLBACK;
  const page = await authorize(handler, authorizeQuery({ ...ask, verifier }), cookie);
  const answer = await consent(handler, page, cookie, ask.give ?? 'photos.read offline_access');
  if (answer.status !== 200) throw new Error(`consent: ${answer.status} ${JSON.stringify(answer.body)}`);
  const back = new URL(answer.body.url);
  const code = back.searchParams.get('code')!;
  const exchange = { grant_type: 'authorization_code', code, code_verifier: verifier, client_id: clientId, redirect_uri: redirectUri, resource: RESOURCE };
  const tokens = await token(handler, exchange);
  return { back, exchange, tokens };
}

export function refresh(handler: Handler, refreshToken: string, clientId = CLAUDE) {
  return token(handler, { grant_type: 'refresh_token', refresh_token: refreshToken, client_id: clientId, resource: RESOURCE });
}
