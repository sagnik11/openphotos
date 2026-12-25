// Test helpers: configuration, an in-memory Better Auth (no Postgres) and HTTP-level requests.
import { createHmac } from 'node:crypto';
import { betterAuth } from 'better-auth';
import { memoryAdapter } from 'better-auth/adapters/memory';
import type { ConnectDeps } from '../src/connect.ts';
import type pg from 'pg';
import { authOptions, sessionCookieName, type Auth } from '../src/auth.ts';
import { CLIENT_IP_HEADER } from '../src/client-ip.ts';
import { loadConfig, type Config } from '../src/config.ts';
import { CSRF_HEADER } from '../src/guard.ts';
import { hashPassword } from '../src/password.ts';
import { createHandler } from '../src/server.ts';

export const PUBLIC_URL = 'https://photos.example.test';
export const SECRET = 'test-better-auth-secret-0123456789abcdef';
export const SETUP_TOKEN = 'test-setup-token-0123456789abcdef';
export const PASSWORD = 'lantern-orchard-copper-91';

export function testConfig(env: Record<string, string> = {}): Config {
  return loadConfig({
    OPENPHOTOS_ENVIRONMENT: 'test',
    BETTER_AUTH_SECRET: SECRET,
    OPENPHOTOS_PUBLIC_URL: PUBLIC_URL,
    OPENPHOTOS_SETUP_TOKEN: SETUP_TOKEN,
    ...env,
  });
}

export type Handler = (request: Request) => Promise<Response>;

export interface RequestOptions {
  body?: unknown;
  cookie?: string | null;
  headers?: Record<string, string>;
  /** Send the X-OpenPhotos-CSRF header (default true). */
  csrf?: boolean;
  /** Origin header value; null leaves it out. Defaults to the public URL. */
  origin?: string | null;
  ip?: string;
}

export function request(method: string, path: string, options: RequestOptions = {}): Request {
  const headers = new Headers(options.headers);
  if (options.csrf !== false) headers.set(CSRF_HEADER, '1');
  const origin = options.origin === undefined ? PUBLIC_URL : options.origin;
  if (origin !== null) headers.set('origin', origin);
  if (options.cookie) headers.set('cookie', options.cookie);
  headers.set(CLIENT_IP_HEADER, options.ip ?? '203.0.113.10');
  let body: string | undefined;
  if (options.body !== undefined) {
    headers.set('content-type', 'application/json');
    body = JSON.stringify(options.body);
  }
  return new Request(`${PUBLIC_URL}/api/auth${path}`, { method, headers, body });
}

export interface Reply {
  status: number;
  body: any;
  headers: Headers;
  /** `name=value` of the session cookie set by this response, if any. */
  sessionCookie: string | null;
  setCookies: string[];
}

export async function send(handler: Handler, method: string, path: string, options: RequestOptions = {}, config?: Config): Promise<Reply> {
  const response = await handler(request(method, path, options));
  const text = await response.text();
  const setCookies = response.headers.getSetCookie();
  const name = sessionCookieName(config ?? { cookieSecure: true });
  const session = setCookies.find((cookie) => cookie.startsWith(`${name}=`));
  return {
    status: response.status,
    body: text ? JSON.parse(text) : null,
    headers: response.headers,
    sessionCookie: session ? session.split(';')[0]! : null,
    setCookies,
  };
}

/** The cookie value FastAPI accepts for `token` (server/src/openphotos/auth/session.py). */
export function signLikeFastApi(token: string, secret: string): string {
  const signature = createHmac('sha256', secret).update(token, 'utf8').digest('base64');
  return encodeURIComponent(`${token}.${signature}`);
}

/** The token inside a signed cookie value, verified the way FastAPI verifies it. */
export function unsignLikeFastApi(value: string, secret: string): string | null {
  const decoded = value.includes('%') ? decodeURIComponent(value) : value;
  const dot = decoded.lastIndexOf('.');
  if (dot < 1) return null;
  const token = decoded.slice(0, dot);
  return signLikeFastApi(token, secret) === encodeURIComponent(decoded) ? token : null;
}

export interface AuditRow {
  actorId: string | null;
  action: string;
  target: string | null;
  detail: Record<string, unknown> | null;
}

/**
 * A stand-in for pg.Pool that records audit rows and answers every other query with no rows.
 * Enough for Better Auth's own routes, whose data goes through the memory adapter.
 */
export function recordingPool(): { pool: pg.Pool; audits: AuditRow[] } {
  const audits: AuditRow[] = [];
  const query = async (sql: string, params: unknown[] = []) => {
    if (sql.startsWith('INSERT INTO audit_log')) {
      audits.push({
        actorId: params[1] as string | null,
        action: params[2] as string,
        target: params[3] as string | null,
        detail: params[4] ? JSON.parse(params[4] as string) : null,
      });
    }
    return { rows: [], rowCount: 0 };
  };
  const connect = async () => ({ query, release: () => undefined });
  return { pool: { query, connect } as unknown as pg.Pool, audits };
}

export interface MemoryHarness {
  auth: Auth;
  handler: Handler;
  config: Config;
  db: Record<string, Record<string, unknown>[]>;
  audits: AuditRow[];
  addUser(options?: { role?: string; password?: string; email?: string; banned?: boolean }): Promise<{ id: string; email: string }>;
  signIn(email: string, password?: string, ip?: string): Promise<Reply>;
}

let counter = 0;

/** Better Auth with the production options, but an in-memory database instead of Postgres. */
export async function memoryHarness(env: Record<string, string> = {}, fetchClient?: ConnectDeps['fetchClient']): Promise<MemoryHarness> {
  const config = testConfig(env);
  const { pool, audits } = recordingPool();
  const db: MemoryHarness['db'] = {
    users: [],
    sessions: [],
    accounts: [],
    verifications: [],
    rate_limits: [],
    passkeys: [],
    jwks: [],
    oauth_clients: [],
    oauth_resources: [],
    oauth_client_resources: [],
    oauth_refresh_tokens: [],
    oauth_access_tokens: [],
    oauth_consents: [],
    oauth_client_assertions: [],
  };
  const options = authOptions({ config, pool, setupToken: SETUP_TOKEN, fetchClient });
  const auth = betterAuth({ ...options, database: memoryAdapter(db) }) as unknown as Auth;
  const handler = createHandler(auth);
  const context = await auth.$context;
  return {
    auth,
    handler,
    config,
    db,
    audits,
    async addUser({ role = 'owner', password = PASSWORD, email, banned = false } = {}) {
      counter += 1;
      const user = await context.internalAdapter.createUser({
        email: email ?? `user${counter}@example.test`,
        name: `User ${counter}`,
        role,
        banned,
      } as never, { method: 'admin' });
      await context.internalAdapter.linkAccount({
        userId: user.id,
        providerId: 'credential',
        accountId: user.id,
        password: await hashPassword(password),
      } as never);
      return { id: user.id, email: user.email };
    },
    signIn(email, password = PASSWORD, ip) {
      return send(handler, 'POST', '/sign-in/email', { body: { email, password }, ip }, config);
    },
  };
}
