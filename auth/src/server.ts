// HTTP entry point: plain node:http in front of Better Auth's fetch-style handler.
//
// /api/auth/health answers without touching the database (liveness for compose). Every other
// request goes through the guard (allowlist and CSRF, src/guard.ts) and then to Better Auth.
// Anything outside /api/auth is 404: the reverse proxy routes /api/auth/* here, /api/* to
// FastAPI and / to the web client.
import { createServer, type Server } from 'node:http';
import { toNodeHandler } from 'better-auth/node';
import { BASE_PATH, type Auth } from './auth.ts';
import { setClientIpHeader } from './client-ip.ts';
import type { Config } from './config.ts';
import { BASE_ROUTES, guardRequest, routeTable, type RouteTable } from './guard.ts';
import { PASSKEY_ROUTES } from './passkeys.ts';

export const HEALTH_PATH = `${BASE_PATH}/health`;

/** Better Auth's handler behind the guard. Tests call this directly with `Request` objects. */
export function createHandler(auth: Auth, routes: RouteTable = routeTable({ ...BASE_ROUTES, ...PASSKEY_ROUTES })) {
  return async (request: Request): Promise<Response> => {
    const refused = guardRequest(request, BASE_PATH, routes);
    if (refused) return refused;
    const response = await auth.handler(request);
    // Auth responses carry session state; never let a cache keep them.
    const headers = new Headers(response.headers);
    headers.set('cache-control', 'no-store');
    headers.set('x-content-type-options', 'nosniff');
    return new Response(response.body, { status: response.status, statusText: response.statusText, headers });
  };
}

export function createHttpServer(config: Config, handler: (request: Request) => Promise<Response>): Server {
  const nodeHandler = toNodeHandler(handler);
  return createServer((req, res) => {
    const path = (req.url ?? '/').split('?')[0];
    if (path === HEALTH_PATH && (req.method === 'GET' || req.method === 'HEAD')) {
      res.writeHead(200, { 'content-type': 'application/json', 'cache-control': 'no-store' });
      res.end(req.method === 'HEAD' ? undefined : JSON.stringify({ status: 'ok' }));
      return;
    }
    if (path !== BASE_PATH && !path?.startsWith(`${BASE_PATH}/`)) {
      res.writeHead(404, { 'content-type': 'application/json' });
      res.end(JSON.stringify({ code: 'NOT_FOUND', message: 'Not found.' }));
      return;
    }
    setClientIpHeader(req, config.forwardedAllowIps);
    void nodeHandler(req, res);
  });
}
