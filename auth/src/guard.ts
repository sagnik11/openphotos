// Request guard that runs before Better Auth sees a request (src/server.ts createHandler).
//
// 1. Allowlist. Only the routes OpenPhotos uses are reachable; every other Better Auth route
//    (sign-up, email flows, social sign-in, account deletion, impersonation, ...) answers 404,
//    including routes a future Better Auth version adds. This is stricter than `disabledPaths`.
// 2. CSRF, the same contract as the FastAPI middleware: every POST, PUT, PATCH and DELETE must
//    carry `X-OpenPhotos-CSRF: 1`, and requests whose Sec-Fetch-Site is `cross-site` or
//    `same-site` are refused. Better Auth's own origin check (trustedOrigins) still runs after
//    this for requests that carry cookies. The header also protects the cookie-less routes
//    (sign-in, setup, invite acceptance) against login CSRF. The one exception is the token route
//    of connected apps: another server calls it, and its cookies are thrown away before anything
//    reads them.
export const CSRF_HEADER = 'x-openphotos-csrf';
export const CSRF_VALUE = '1';
const UNSAFE_METHODS = new Set(['POST', 'PUT', 'PATCH', 'DELETE']);
const REFUSED_FETCH_SITES = new Set(['cross-site', 'same-site']);

export type RouteTable = ReadonlyMap<string, ReadonlySet<string>>;

export function routeTable(routes: Record<string, string[]>): RouteTable {
  return new Map(Object.entries(routes).map(([path, methods]) => [path, new Set(methods)]));
}

/** Routes reachable over HTTP, relative to the base path. */
export const BASE_ROUTES: Record<string, string[]> = {
  // Better Auth core
  '/ok': ['GET'],
  '/get-session': ['GET', 'POST'],
  '/sign-in/email': ['POST'],
  '/sign-out': ['POST'],
  '/list-sessions': ['GET'],
  '/revoke-session': ['POST'],
  '/revoke-sessions': ['POST'],
  '/revoke-other-sessions': ['POST'],
  '/change-password': ['POST'],
  '/update-user': ['POST'],
  // Admin plugin (permissions per role in src/access.ts)
  '/admin/list-users': ['GET'],
  '/admin/set-role': ['POST'],
  '/admin/ban-user': ['POST'],
  '/admin/unban-user': ['POST'],
  // OpenPhotos (src/plugin.ts)
  '/setup/status': ['GET'],
  '/setup': ['POST'],
  '/invite/create': ['POST'],
  '/invite/list': ['GET'],
  '/invite/revoke': ['POST'],
  '/invite/accept': ['POST'],
  '/forgot-password': ['POST'],
  '/link/inspect': ['POST'],
  '/link/reset-password': ['POST'],
  '/admin/create-reset-link': ['POST'],
};

function json(status: number, code: string, message: string): Response {
  return new Response(JSON.stringify({ code, message }), {
    status,
    headers: { 'content-type': 'application/json', 'cache-control': 'no-store' },
  });
}

/** Called by other servers, with a code or a token in the body and never with a cookie (src/connect.ts). */
const NO_COOKIE_ROUTES: ReadonlySet<string | null> = new Set(['/oauth2/token']);

export function guardRequest(request: Request, basePath: string, routes: RouteTable): Response | null {
  const method = request.method.toUpperCase();
  const pathname = new URL(request.url).pathname;
  const path = pathname.startsWith(basePath) ? pathname.slice(basePath.length) || '/' : null;
  const allowed = path === null ? undefined : routes.get(path);
  if (!allowed) return json(404, 'NOT_FOUND', 'Not found.');
  if (!allowed.has(method) && !(method === 'HEAD' && allowed.has('GET'))) {
    return json(405, 'METHOD_NOT_ALLOWED', 'Method not allowed.');
  }
  if (UNSAFE_METHODS.has(method) && !NO_COOKIE_ROUTES.has(path)) {
    const site = request.headers.get('sec-fetch-site');
    if (site !== null && REFUSED_FETCH_SITES.has(site.toLowerCase())) {
      return json(403, 'CSRF_FAILED', 'Cross-site requests are not allowed.');
    }
    if (request.headers.get(CSRF_HEADER) !== CSRF_VALUE) {
      return json(403, 'CSRF_FAILED', 'Missing the X-OpenPhotos-CSRF header.');
    }
  }
  return null;
}
