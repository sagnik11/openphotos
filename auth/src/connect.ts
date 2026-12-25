// Connecting an app such as Claude (docs/design/connecting-agents.md): the sign-in, the consent and
// the tokens for the server's `/mcp`. Better Auth's `mcp()` is the OAuth 2.1 provider, `cimd()` lets
// an app name itself by the address of its own description (a Client ID Metadata Document) and `jwt()`
// signs the access tokens. This file sets them up and holds the rules around them:
//
// - Nothing happens without a session: a request from nobody goes to the page, which asks for the
//   sign-in, before the app is looked at. So an outsider cannot make this server fetch anything.
// - The person is asked every time. A consent given before is never used silently.
// - Only the parameters this server knows are read (`cleanAuthorize`). A request that cannot work
//   ends on our own page: until the person has answered, nothing sends the browser to the app
//   (`staysHere`), or this server's address would lead anywhere.
// - Saying yes needs a session of the last hours, like adding a passkey: it outlives the session.
// - Only public clients (PKCE, no secret), authorization code and refresh token, `/mcp` only.
// - The token endpoint takes no cookie, and knows only apps that a person has seen.
//
// A row of `oauth_consents` is a connection. The server reads it with every request to `/mcp`, so
// removing it ends the access at once, whatever tokens are still about.
import { cimd } from '@better-auth/cimd';
import { fetchClientMetadataResource } from '@better-auth/cimd/node';
import { mcp } from '@better-auth/mcp';
import type { BetterAuthPlugin } from 'better-auth';
import { APIError, createAuthEndpoint, createAuthMiddleware, getSessionFromCtx, isAPIError, sessionMiddleware } from 'better-auth/api';
import { jwt } from 'better-auth/plugins/jwt';
import type pg from 'pg';
import * as z from 'zod';
import { audit } from './audit.ts';
import { clientIp } from './client-ip.ts';
import type { Config } from './config.ts';
import type { Queryable } from './db.ts';
import { apiError, errors } from './errors.ts';
import { jwksSchema, oauthSchema } from './schema.ts';

export const LOOK = 'photos.read';
export const ORGANISE = 'photos.organise';
/** Lets the app stay connected: without it there is no refresh token. */
const STAY = 'offline_access';
const PERMISSIONS: readonly string[] = [LOOK, ORGANISE];
const SCOPES: readonly string[] = [...PERMISSIONS, STAY];

export const AUTHORIZE_PATH = '/oauth2/authorize';
export const TOKEN_PATH = '/oauth2/token';
const CONSENT_PATH = '/oauth2/consent';
const INSPECT_PATH = '/connect/inspect';

/** Routes reachable over HTTP (merged into the allowlist, src/guard.ts). */
export const CONNECT_ROUTES: Record<string, string[]> = {
  [AUTHORIZE_PATH]: ['GET'],
  [TOKEN_PATH]: ['POST'],
  [CONSENT_PATH]: ['POST'],
  [INSPECT_PATH]: ['POST'],
};

/** The key of the owner's switch in `settings`; no row means on (server: agents/connections.py). */
export const SETTING = 'agents';

const DAY = 24 * 60 * 60;
const ACCESS_SECONDS = 15 * 60;
/** Moves with every use, so a connection that nobody uses for this long ends. */
const REFRESH_SECONDS = 60 * DAY;

const PUBLIC_CLIENT = { client_uri: 'https://claude.ai', response_types: ['code'], token_endpoint_auth_method: 'none' };

/**
 * The apps this server knows by name, as they describe themselves (2026-12-25). Everything else
 * gets a warning on the page. The copy is used when claude.ai does not give its own, so that this
 * service needs no way out to the internet for them (compose.yml gives it none).
 */
export const KNOWN_CLIENTS: ReadonlyMap<string, Record<string, unknown>> = new Map(
  [
    {
      client_id: 'https://claude.ai/oauth/mcp-oauth-client-metadata',
      client_name: 'Claude',
      redirect_uris: ['https://claude.ai/api/mcp/auth_callback'],
      grant_types: ['authorization_code', 'refresh_token', 'urn:ietf:params:oauth:grant-type:jwt-bearer'],
      ...PUBLIC_CLIENT,
    },
    {
      client_id: 'https://claude.ai/oauth/claude-code-client-metadata',
      client_name: 'Claude Code',
      redirect_uris: ['http://localhost/callback', 'http://127.0.0.1/callback'],
      grant_types: ['authorization_code', 'refresh_token'],
      application_type: 'native',
      ...PUBLIC_CLIENT,
    },
  ].map((document) => [document.client_id, document]),
);

type FetchClient = typeof fetchClientMetadataResource;

/** The whole body. The provider refuses a description of more than 5 KB; this only keeps it from being endless. */
async function bodyOf(response: Response): Promise<Uint8Array<ArrayBuffer>> {
  const parts: Uint8Array[] = [];
  let size = 0;
  for await (const part of response.body ?? []) {
    size += part.byteLength;
    if (size > 64 * 1024) throw new Error('too long');
    parts.push(part);
  }
  return new Uint8Array(Buffer.concat(parts));
}

/** Gets the description of an app; of a known one in three seconds, or the copy above. */
export function withKnownClients(fetchClient: FetchClient): FetchClient {
  return async (address, init) => {
    const document = KNOWN_CLIENTS.get(String(address));
    if (!document) return fetchClient(address, init);
    const limit = AbortSignal.timeout(3000);
    try {
      const response = await fetchClient(address, { ...init, signal: init?.signal ? AbortSignal.any([init.signal, limit]) : limit });
      if (response.status === 304) return response;
      // Read here, so that an answer that breaks off halfway counts as none.
      if (response.status === 200) return new Response(await bodyOf(response), { headers: response.headers });
      await response.body?.cancel();
    } catch {
      // No way out, or claude.ai is down.
    }
    return new Response(JSON.stringify(document), { headers: { 'content-type': 'application/json' } });
  };
}

export function mcpUrl(config: Pick<Config, 'publicUrl'>): string {
  return `${config.publicUrl}/mcp`;
}

/** The page of the web client that shows the sign-in, the question and what went wrong. */
function page(config: Pick<Config, 'publicUrl'>, query: string): string {
  return `${config.publicUrl}/connect?${query}`;
}

const AUTHORIZE_PARAMS = ['response_type', 'client_id', 'redirect_uri', 'scope', 'state', 'code_challenge', 'code_challenge_method', 'resource'];

/**
 * The request to `/oauth2/authorize` as Better Auth gets to see it: known parameters only, each
 * once, and always with `prompt=consent`. Null when a parameter is there twice, and for everything
 * that Better Auth would answer by sending the browser to the app with an error: another kind of
 * answer, no PKCE, another resource, a permission nobody knows. (Claude asks for exactly what
 * `/mcp` names in its 401, and for `offline_access`.)
 */
export function cleanAuthorize(request: Request, config: Pick<Config, 'publicUrl'>): Request | null {
  const url = new URL(request.url);
  const params = new URLSearchParams();
  for (const name of AUTHORIZE_PARAMS) {
    const values = url.searchParams.getAll(name);
    if (values.length > 1) return null;
    if (values[0]) params.set(name, values[0]);
  }
  if (!params.has('scope')) params.set('scope', `${LOOK} ${STAY}`);
  if (!params.has('resource')) params.set('resource', mcpUrl(config));
  const works =
    params.get('response_type') === 'code' &&
    params.get('code_challenge_method') === 'S256' &&
    /^[A-Za-z0-9_-]{43}$/.test(params.get('code_challenge') ?? '') &&
    params.get('resource') === mcpUrl(config) &&
    params
      .get('scope')!
      .split(' ')
      .every((scope) => SCOPES.includes(scope));
  if (!works) return null;
  params.set('prompt', 'consent');
  url.search = params.toString();
  return new Request(url, { method: request.method, headers: request.headers });
}

/** Whether an answer of `/oauth2/authorize` leaves the browser on this server. */
export function staysHere(response: Response, config: Pick<Config, 'publicUrl'>): boolean {
  const target = response.headers.get('location');
  return target === null || new URL(target, config.publicUrl).origin === new URL(config.publicUrl).origin;
}

/** The request to `/oauth2/token` without anything a browser adds, or that a public client has not. */
export function cleanToken(request: Request): Request {
  const headers = new Headers(request.headers);
  for (const name of ['cookie', 'authorization', 'dpop', 'origin', 'referer']) headers.delete(name);
  return new Request(request, { headers });
}

async function switchedOn(pool: Queryable): Promise<boolean> {
  const found = await pool.query(`SELECT 1 FROM settings WHERE key = $1 AND value = 'false'::jsonb`, [SETTING]);
  return !found.rows.length;
}

/**
 * Ends every connection of a user: with a new password, and when an account is disabled. A code
 * that was given out and not used yet goes too. Returns how many there were.
 */
export async function endConnections(db: Queryable, userId: string): Promise<number> {
  const result = await db.query(
    `WITH codes AS (
       DELETE FROM verifications WHERE value LIKE '{"type":"authorization_code"%' AND value LIKE '%"userId":"' || $1::text || '"%'
     ), access AS (
       DELETE FROM oauth_access_tokens WHERE user_id = $1::text::uuid
     ), refresh AS (
       DELETE FROM oauth_refresh_tokens WHERE user_id = $1::text::uuid
     )
     DELETE FROM oauth_consents WHERE user_id = $1::text::uuid`,
    [userId],
  );
  return result.rowCount ?? 0;
}

/**
 * What is left of an earlier connection of this person and app, before there is a new one. A
 * refresh or a code that is exchanged in the moment of "Disconnect" can write its token after the
 * others were removed. It opens nothing, but would come to life with the new connection.
 */
async function forgetEarlier(db: Queryable, userId: string, clientId: string): Promise<void> {
  await db.query(
    `WITH earlier AS (
       SELECT $1::text::uuid AS user_id, $2::text AS client_id
       WHERE NOT EXISTS (SELECT 1 FROM oauth_consents WHERE user_id = $1::text::uuid AND client_id = $2::text)
     ), codes AS (
       DELETE FROM verifications v USING earlier e
       WHERE v.value LIKE '{"type":"authorization_code"%'
         AND strpos(v.value, '"userId":"' || e.user_id || '"') > 0
         AND strpos(v.value, to_json(e.client_id)::text) > 0
     ), access AS (
       DELETE FROM oauth_access_tokens t USING earlier e WHERE t.user_id = e.user_id AND t.client_id = e.client_id
     )
     DELETE FROM oauth_refresh_tokens t USING earlier e WHERE t.user_id = e.user_id AND t.client_id = e.client_id`,
    [userId, clientId],
  );
}

function oauthError(status: 'BAD_REQUEST' | 'UNAUTHORIZED', error: string, description: string): APIError {
  return new APIError(status, { error, error_description: description });
}

/** A name an app gives itself, fit to be shown: no line breaks, no control or direction marks. */
export function plainName(name: unknown): string | null {
  if (typeof name !== 'string') return null;
  const plain = name
    .replace(/[\p{Cc}\p{Cf}\p{Zl}\p{Zp}]/gu, ' ')
    .replace(/\s+/g, ' ')
    .trim();
  return plain.length > 60 ? `${plain.slice(0, 60)}…` : plain || null;
}

const LOOPBACK = new Set(['localhost', '127.0.0.1', '[::1]']);

/**
 * Where an answer goes, as the page tells it: a site, a program on this computer (null), or the
 * kind of address (`example:`) that some program there opens. Only a web address has a host that
 * means anything: `evil://claude.ai/callback` goes nowhere near claude.ai.
 */
export function destination(address: string): string | null {
  const target = new URL(address);
  if (target.protocol !== 'https:' && target.protocol !== 'http:') return target.protocol;
  return LOOPBACK.has(target.hostname) ? null : target.host;
}

interface ClientRow {
  clientId: string;
  name?: string | null;
}

/** The rules above, the page's question and the audit entries. Comes before `mcp()` in the list. */
export function connectRules({ config, pool }: { config: Config; pool: pg.Pool }) {
  const freshMs = config.elevatedSessionHours * 3600 * 1000;
  return {
    id: 'openphotos-connect',
    rateLimit: [{ pathMatcher: (path: string) => path === INSPECT_PATH || path === CONSENT_PATH, window: 60, max: 20 }],
    endpoints: {
      /**
       * What the page tells about the app that asks. `oauth_query` is the query the page was opened
       * with, signed by this service ten minutes ago at most (the provider checks it before this).
       */
      inspectConnect: createAuthEndpoint(
        INSPECT_PATH,
        { method: 'POST', use: [sessionMiddleware], body: z.object({ oauth_query: z.string().min(1).max(16_384) }) },
        async (ctx) => {
          const query = new URLSearchParams(ctx.body.oauth_query);
          const client = await ctx.context.adapter.findOne<ClientRow>({
            model: 'oauthClient',
            where: [{ field: 'clientId', value: query.get('client_id') ?? '' }],
          });
          if (!client) throw apiError('NOT_FOUND', 'APP_NOT_FOUND', 'This app is not known.');
          const scopes = (query.get('scope') ?? '').split(' ');
          ctx.setHeader('cache-control', 'no-store');
          return ctx.json({
            name: plainName(client.name),
            /** Who describes the app: the host of its description. */
            site: new URL(client.clientId).host,
            known: KNOWN_CLIENTS.has(client.clientId),
            sendsTo: destination(query.get('redirect_uri') ?? ''),
            permissions: PERMISSIONS.filter((scope) => scopes.includes(scope)),
            stays: scopes.includes(STAY),
          });
        },
      ),
    },
    hooks: {
      before: [
        {
          matcher: (ctx) => ctx.path === AUTHORIZE_PATH,
          handler: createAuthMiddleware(async (ctx) => {
            if (!(await switchedOn(pool))) throw ctx.redirect(page(config, 'error=off'));
            if (await getSessionFromCtx(ctx as never)) return;
            throw ctx.redirect(page(config, ctx.request ? new URL(ctx.request.url).searchParams.toString() : 'error=invalid_request'));
          }),
        },
        {
          matcher: (ctx) => ctx.path === CONSENT_PATH || ctx.path === INSPECT_PATH,
          handler: createAuthMiddleware(async (ctx) => {
            if (!(await switchedOn(pool))) throw apiError('NOT_FOUND', 'CONNECT_OFF', 'Connected apps are switched off on this server.');
            const body = (ctx.body ?? {}) as Record<string, unknown>;
            if (typeof body.oauth_query !== 'string') throw apiError('BAD_REQUEST', 'INVALID_REQUEST', 'The request is not complete.');
            if (ctx.path === INSPECT_PATH || body.accept !== true) return;
            // The page always says what was ticked: never "everything that was asked for".
            const given = typeof body.scope === 'string' ? body.scope.split(' ') : [];
            if (!given.some((scope) => PERMISSIONS.includes(scope))) {
              throw apiError('BAD_REQUEST', 'NO_PERMISSION_CHOSEN', 'Choose at least one permission.');
            }
            const session = (await getSessionFromCtx(ctx as never)) as { session: { createdAt: Date | string }; user: { id: string } } | null;
            if (!session) throw errors.unauthorized();
            if (Date.now() - new Date(session.session.createdAt).getTime() >= freshMs) throw errors.notFresh();
            // Whether this question was really asked is looked at after this. It does not matter
            // here: what is removed was of no use to anybody.
            await forgetEarlier(pool, session.user.id, new URLSearchParams(body.oauth_query).get('client_id') ?? '');
          }),
        },
        {
          matcher: (ctx) => ctx.path === TOKEN_PATH,
          handler: createAuthMiddleware(async (ctx) => {
            const body = (ctx.body ?? {}) as Record<string, unknown>;
            if (body.client_secret !== undefined || body.client_assertion !== undefined) {
              throw oauthError('UNAUTHORIZED', 'invalid_client', 'only public clients can be used here');
            }
            const clientId = typeof body.client_id === 'string' ? body.client_id : '';
            // Known means: a person who is signed in has seen it. Nothing is fetched for anybody else.
            const known = clientId && (await ctx.context.adapter.findOne({ model: 'oauthClient', where: [{ field: 'clientId', value: clientId }] }));
            if (!known) throw oauthError('UNAUTHORIZED', 'invalid_client', 'unknown client');
            if (!(await switchedOn(pool))) throw oauthError('BAD_REQUEST', 'invalid_grant', 'connected apps are switched off on this server');
          }),
        },
      ],
      after: [
        {
          matcher: (ctx) => ctx.path === CONSENT_PATH,
          handler: createAuthMiddleware(async (ctx) => {
            const body = (ctx.body ?? {}) as Record<string, unknown>;
            const user = ctx.context.session?.user as { id: string } | undefined;
            if (isAPIError(ctx.context.returned) || body.accept !== true || !user) return;
            await audit(pool, 'agent.connect', {
              actorId: user.id,
              target: user.id,
              detail: {
                app: new URLSearchParams(String(body.oauth_query)).get('client_id'),
                permissions: String(body.scope)
                  .split(' ')
                  .filter((scope) => PERMISSIONS.includes(scope)),
                ip: clientIp(ctx.request?.headers ?? ctx.headers),
              },
            });
          }),
        },
      ],
    },
  } satisfies BetterAuthPlugin;
}

export interface ConnectDeps {
  config: Config;
  pool: pg.Pool;
  /** Gets the description of an app (tests use their own). */
  fetchClient?: FetchClient;
}

export function connectPlugins(deps: ConnectDeps): BetterAuthPlugin[] {
  const { config } = deps;
  if (!config.agents) return [];
  const { host } = new URL(config.publicUrl);
  return [
    connectRules(deps),
    jwt({
      disableSettingJwtHeader: true,
      // The server verifies this one kind of signature (server: agents/tokens.py).
      jwks: { keyPairConfig: { alg: 'EdDSA', crv: 'Ed25519' } },
      schema: jwksSchema,
    }),
    mcp({
      resource: mcpUrl(config),
      loginPage: `${config.publicUrl}/connect`,
      consentPage: `${config.publicUrl}/connect`,
      scopes: [LOOK, ORGANISE, STAY],
      grantTypes: ['authorization_code', 'refresh_token'],
      allowDynamicClientRegistration: false,
      allowUnauthenticatedClientRegistration: false,
      accessTokenExpiresIn: ACCESS_SECONDS,
      refreshTokenExpiresIn: REFRESH_SECONDS,
      // An app that lost the answer to a refresh may ask once more; after that a used token ends
      // the whole family.
      refreshTokenReuseInterval: 30,
      storeTokens: 'hashed',
      rateLimit: { token: { window: 60, max: 30 }, authorize: { window: 60, max: 30 } },
      schema: oauthSchema,
    }),
    cimd({
      // Resolves the name once, refuses every address that is not public, connects to exactly that
      // address, follows no redirect, reads 5 KB in 5 seconds.
      fetchClientMetadataResource: withKnownClients(deps.fetchClient ?? fetchClientMetadataResource),
      metadataProfile: 'mcp-2026-07-28',
      isMetadataDocumentUrlAllowed: (address) => {
        const url = new URL(address);
        return url.port === '' && url.host !== host;
      },
    }),
  ];
}
