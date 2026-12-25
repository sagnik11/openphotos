// HTTP entry point: plain node:http in front of Better Auth's fetch-style handler.
//
// /api/auth/health reports whether the database answers (200, or 503 `unhealthy` while it does
// not). Every other request goes through the guard (allowlist and CSRF, src/guard.ts) and then to
// Better Auth; while the database is down those answer 503 `DATABASE_UNAVAILABLE`. Anything
// outside /api/auth is 404: the reverse proxy routes /api/auth/* here, /api/* to FastAPI and /
// to the web client.
import { createServer, type Server } from 'node:http';
import { toNodeHandler } from 'better-auth/node';
import { BASE_PATH, type Auth } from './auth.ts';
import { setClientIpHeader } from './client-ip.ts';
import type { Config } from './config.ts';
import { AUTHORIZE_PATH, CONNECT_ROUTES, TOKEN_PATH, cleanAuthorize, cleanToken, staysHere } from './connect.ts';
import { isDatabaseUnavailable, pingDatabase, type Pingable } from './db.ts';
import { BASE_ROUTES, guardRequest, routeTable, type RouteTable } from './guard.ts';
import { log } from './log.ts';
import { PASSKEY_ROUTES } from './passkeys.ts';

export const HEALTH_PATH = `${BASE_PATH}/health`;

const JSON_HEADERS = { 'content-type': 'application/json', 'cache-control': 'no-store' };

/** 503: the database cannot be reached. The client retries; nothing is wrong with the request. */
export function databaseUnavailable(): Response {
  const body = { code: 'DATABASE_UNAVAILABLE', message: 'The service is temporarily unavailable. Try again in a moment.' };
  return new Response(JSON.stringify(body), { status: 503, headers: { ...JSON_HEADERS, 'retry-after': '5' } });
}

function internalError(): Response {
  const body = { code: 'INTERNAL_ERROR', message: 'Something went wrong.' };
  return new Response(JSON.stringify(body), { status: 500, headers: JSON_HEADERS });
}

function toConnectPage(error: string): Response {
  return new Response(null, { status: 302, headers: { location: `/connect?error=${error}`, 'cache-control': 'no-store' } });
}

/**
 * Better Auth's handler behind the guard. Tests call this directly with `Request` objects.
 *
 * With `database`, a request that fails while the database is down answers 503 with a JSON body
 * instead of dropping the connection or taking the process down. Better Auth turns most errors
 * into its own 500, so a 5xx is checked against the database (`SELECT 1`) before it is passed on.
 */
export function createHandler(auth: Auth, routes: RouteTable = routeTable({ ...BASE_ROUTES, ...PASSKEY_ROUTES, ...CONNECT_ROUTES }), database?: Pingable) {
  return async (received: Request): Promise<Response> => {
    const refused = guardRequest(received, BASE_PATH, routes);
    if (refused) return refused;
    let request = received;
    const { pathname } = new URL(received.url);
    if (pathname === `${BASE_PATH}${TOKEN_PATH}`) request = cleanToken(received);
    const authorizing = pathname === `${BASE_PATH}${AUTHORIZE_PATH}`;
    if (authorizing) {
      const clean = cleanAuthorize(received, { publicUrl: auth.options.baseURL });
      if (!clean) return toConnectPage('invalid_request');
      request = clean;
    }
    let response: Response;
    try {
      response = await auth.handler(request);
    } catch (error) {
      if (isDatabaseUnavailable(error) || (database && !(await pingDatabase(database)))) {
        log.warn('request failed: database unavailable', { error: String(error) });
        return databaseUnavailable();
      }
      log.error('request failed', { error: String(error) });
      return internalError();
    }
    if (response.status >= 500 && database && !(await pingDatabase(database))) {
      log.warn('request failed: database unavailable', { status: response.status });
      return databaseUnavailable();
    }
    // A person looks at this one: the page, not JSON (404: the feature is off).
    if (authorizing && response.status >= 400 && response.status < 500) {
      return toConnectPage(response.status === 429 ? 'busy' : response.status === 404 ? 'off' : 'invalid_client');
    }
    // An error that the provider would tell the app. Nobody has said yes to that app yet.
    if (authorizing && !staysHere(response, { publicUrl: auth.options.baseURL })) return toConnectPage('invalid_request');
    // Auth responses carry session state; never let a cache keep them.
    const headers = new Headers(response.headers);
    headers.set('cache-control', 'no-store');
    headers.set('x-content-type-options', 'nosniff');
    return new Response(response.body, { status: response.status, statusText: response.statusText, headers });
  };
}

/** Whether the database answers, asked once at a time and remembered for `ttlMs`. */
export function cachedDatabaseCheck(check: () => Promise<boolean>, ttlMs = 1_000): () => Promise<boolean> {
  let pending: Promise<boolean> | null = null;
  let answeredAt = Number.NEGATIVE_INFINITY;
  let last = false;
  return () => {
    if (pending) return pending;
    if (Date.now() - answeredAt < ttlMs) return Promise.resolve(last);
    pending = check()
      .catch(() => false)
      .then((ok) => {
        last = ok;
        answeredAt = Date.now();
        return ok;
      })
      .finally(() => {
        pending = null;
      });
    return pending;
  };
}

export interface HttpServerOptions {
  /** Health answers 503 while this resolves false. Default: always up. */
  databaseUp?: () => Promise<boolean>;
}

export function createHttpServer(config: Config, handler: (request: Request) => Promise<Response>, options: HttpServerOptions = {}): Server {
  const nodeHandler = toNodeHandler(handler);
  return createServer((req, res) => {
    const path = (req.url ?? '/').split('?')[0];
    if (path === HEALTH_PATH && (req.method === 'GET' || req.method === 'HEAD')) {
      void (async () => {
        const up = options.databaseUp ? await options.databaseUp() : true;
        res.writeHead(up ? 200 : 503, JSON_HEADERS);
        const body = up ? { status: 'ok' } : { status: 'unhealthy', database: 'unreachable' };
        res.end(req.method === 'HEAD' ? undefined : JSON.stringify(body));
      })();
      return;
    }
    if (path !== BASE_PATH && !path?.startsWith(`${BASE_PATH}/`)) {
      res.writeHead(404, { 'content-type': 'application/json' });
      res.end(JSON.stringify({ code: 'NOT_FOUND', message: 'Not found.' }));
      return;
    }
    setClientIpHeader(req, config.forwardedAllowIps);
    // A rejection here would be an unhandled one, which ends the process.
    nodeHandler(req, res).catch((error: unknown) => {
      log.error('request failed', { error: String(error) });
      if (res.headersSent) {
        res.destroy();
        return;
      }
      const reply = isDatabaseUnavailable(error) ? databaseUnavailable() : internalError();
      res.writeHead(reply.status, Object.fromEntries(reply.headers));
      void reply.text().then((text) => res.end(text));
    });
  });
}
