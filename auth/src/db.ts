// Postgres access. The auth service shares the server's database; Alembic (server/migrations)
// owns the schema and Better Auth never migrates it (see README "Database").
import { readFileSync } from 'node:fs';
import type { ConnectionOptions } from 'node:tls';
import { Pool, types, type PoolClient } from 'pg';
import { log } from './log.ts';

export type Queryable = Pick<Pool | PoolClient, 'query'>;

const INT8_OID = 20;

// bigint columns (rate_limits.last_request in Unix milliseconds, passkeys.counter, a WebAuthn
// signature counter up to 2^32) come back as JavaScript numbers instead of strings. Both stay far
// below 2^53, where numbers are exact. Scoped to this pool, not set globally.
const typeParsers = {
  getTypeParser: ((oid: number, format?: 'text' | 'binary') =>
    oid === INT8_OID && format !== 'binary' ? (value: string) => Number(value) : types.getTypeParser(oid, format as 'text')) as typeof types.getTypeParser,
};

/**
 * Accepts the server's SQLAlchemy URL (`postgresql+psycopg://...`) as well as a plain libpq URL,
 * so both services can read the same OPENPHOTOS_DATABASE_URL.
 */
export function toLibpqUrl(url: string): string {
  return url.replace(/^postgres(ql)?\+[a-z0-9_]+:\/\//i, 'postgresql://');
}

/** How long a request waits for a connection before it fails (and answers 503). */
const CONNECTION_TIMEOUT_MS = 5_000;

/**
 * How long an unused connection stays open. node-postgres closes one after 10 seconds by default,
 * so with a hosted database in another region nearly every page load paid for a new TCP, TLS and
 * password handshake (1.5 to 2 seconds measured from India to Virginia).
 */
export const IDLE_TIMEOUT_MS = 10 * 60_000;

/** First TCP keepalive on a quiet connection, so a NAT in between neither drops nor hides it. */
export const KEEPALIVE_DELAY_MS = 30_000;

/** Connections in the auth service's pool when OPENPHOTOS_AUTH_DB_POOL_MAX is not set. */
export const DEFAULT_POOL_MAX = 5;

const SSL_PARAMS = ['sslmode', 'sslrootcert', 'sslcert', 'sslkey', 'uselibpqcompat'] as const;

export class DatabaseUrlError extends Error {}

/**
 * The connection string without its TLS parameters, and the TLS options they mean, with libpq's
 * semantics (the Python server reads the same OPENPHOTOS_DATABASE_URL through libpq):
 *
 *   sslmode absent or disable   no TLS
 *   require                     TLS, certificate not checked (checked against sslrootcert if given,
 *                               as libpq does)
 *   verify-ca                   TLS, chain checked against sslrootcert, host name not checked
 *   verify-full                 TLS, chain and host name checked; against sslrootcert if it names
 *                               a file, else Node's trusted roots (sslrootcert=system means the
 *                               same). PlanetScale Postgres: use this.
 *
 * node-postgres would treat require and verify-ca as verify-full and read sslrootcert=system as a
 * file name; this keeps both services in step. prefer and allow (TLS only if the server offers it)
 * are refused: node-postgres cannot fall back to plain text.
 */
export function connectionOptions(databaseUrl: string, readFile: (path: string) => string = (p) => readFileSync(p, 'utf8')): {
  connectionString: string;
  ssl: false | ConnectionOptions;
} {
  const libpq = toLibpqUrl(databaseUrl);
  let url: URL;
  try {
    url = new URL(libpq);
  } catch {
    // Not a URL (a key=value string, say): leave it to node-postgres.
    return { connectionString: libpq, ssl: false };
  }
  const params = url.searchParams;
  const mode = params.get('sslmode') ?? 'disable';
  const rootcert = params.get('sslrootcert');
  const cert = params.get('sslcert');
  const key = params.get('sslkey');
  for (const name of SSL_PARAMS) params.delete(name);
  const connectionString = url.toString();
  if (mode === 'disable') return { connectionString, ssl: false };
  const ca = rootcert && rootcert !== 'system' ? readFile(rootcert) : undefined;
  const client: ConnectionOptions = {
    ...(cert ? { cert: readFile(cert) } : {}),
    ...(key ? { key: readFile(key) } : {}),
  };
  switch (mode) {
    case 'require':
      return ca
        ? { connectionString, ssl: { ...client, ca, rejectUnauthorized: true, checkServerIdentity: () => undefined } }
        : { connectionString, ssl: { ...client, rejectUnauthorized: false } };
    case 'verify-ca':
      if (!ca) throw new DatabaseUrlError('sslmode=verify-ca needs sslrootcert=<CA file>; use verify-full for a public CA');
      return { connectionString, ssl: { ...client, ca, rejectUnauthorized: true, checkServerIdentity: () => undefined } };
    case 'verify-full':
      return { connectionString, ssl: { ...client, ...(ca ? { ca } : {}), rejectUnauthorized: true } };
    default:
      throw new DatabaseUrlError(`sslmode=${mode} is not supported by the auth service; use disable, require or verify-full`);
  }
}

export function createPool(databaseUrl: string, max = DEFAULT_POOL_MAX): Pool {
  const { connectionString, ssl } = connectionOptions(databaseUrl);
  const pool = new Pool({
    connectionString,
    ssl,
    max,
    types: typeParsers,
    connectionTimeoutMillis: CONNECTION_TIMEOUT_MS,
    idleTimeoutMillis: IDLE_TIMEOUT_MS,
    keepAlive: true,
    keepAliveInitialDelayMillis: KEEPALIVE_DELAY_MS,
  });
  watchPool(pool);
  return pool;
}

/**
 * Keeps a database restart from killing the process. An idle connection that fails reports on the
 * pool, and a connection that fails while a request holds it reports on the client; an 'error'
 * event with no listener is an uncaught exception in Node. Both are only logged here: the pool
 * drops the broken client and the next request opens a new one (or fails with an error that
 * `isDatabaseUnavailable` recognises, which becomes a 503).
 */
export function watchPool(pool: Pick<Pool, 'on'>): void {
  pool.on('error', (error) => {
    log.error('idle database connection failed', { error: error.message });
  });
  pool.on('connect', (client) => {
    client.on('error', (error) => {
      log.error('database connection failed', { error: error.message });
    });
  });
}

const UNAVAILABLE_CODES = new Set([
  'ECONNREFUSED',
  'ECONNRESET',
  'ECONNABORTED',
  'ETIMEDOUT',
  'EPIPE',
  'ENOTFOUND',
  'EAI_AGAIN',
  'EHOSTUNREACH',
  'ENETUNREACH',
  '53300', // too_many_connections
  '57P01', // admin_shutdown
  '57P02', // crash_shutdown
  '57P03', // cannot_connect_now (starting up, recovering)
]);

const UNAVAILABLE_MESSAGES =
  /connection terminated|timeout exceeded when trying to connect|connection error|cannot use a pool after calling end|database system is (starting up|shutting down|in recovery)|server closed the connection unexpectedly/i;

/** True when `error` means "the database cannot be reached right now", not a bug or bad input. */
export function isDatabaseUnavailable(error: unknown, depth = 0): boolean {
  if (typeof error !== 'object' || error === null || depth > 4) return false;
  const { code, message, cause, errors } = error as { code?: unknown; message?: unknown; cause?: unknown; errors?: unknown };
  if (typeof code === 'string' && (UNAVAILABLE_CODES.has(code) || code.startsWith('08'))) return true;
  if (typeof message === 'string' && UNAVAILABLE_MESSAGES.test(message)) return true;
  if (cause !== undefined && isDatabaseUnavailable(cause, depth + 1)) return true;
  // Node reports a refused connection to a host with several addresses as an AggregateError.
  return Array.isArray(errors) && errors.some((inner) => isDatabaseUnavailable(inner, depth + 1));
}

/** What a ping needs: a `query` (a pool, or a stand-in in tests). */
export interface Pingable {
  query: (sql: string) => Promise<unknown>;
}

/** `SELECT 1` with a deadline. Resolves true when the database answered. */
export async function pingDatabase(pool: Pingable, timeoutMs = 2_000): Promise<boolean> {
  let timer: NodeJS.Timeout | undefined;
  try {
    await Promise.race([
      pool.query('SELECT 1'),
      new Promise<never>((_, reject) => {
        timer = setTimeout(() => reject(new Error('database ping timed out')), timeoutMs);
      }),
    ]);
    return true;
  } catch {
    return false;
  } finally {
    clearTimeout(timer);
  }
}

export interface BackoffOptions {
  baseMs?: number;
  maxMs?: number;
  /** Stop waiting (shutdown): `waitForDatabase` then resolves false. */
  stopped?: () => boolean;
  onRetry?: (attempt: number, delayMs: number) => void;
  sleep?: (ms: number) => Promise<void>;
}

/** Delay before retry number `attempt` (1 for the first): doubling up to `maxMs`, with jitter. */
export function backoffDelay(attempt: number, baseMs = 500, maxMs = 15_000): number {
  const delay = Math.min(maxMs, baseMs * 2 ** Math.max(0, attempt - 1));
  return Math.round(delay * (0.75 + Math.random() * 0.5));
}

/**
 * Waits for the database at startup instead of exiting while it is still starting (compose starts
 * both at once, and a restart of Postgres takes a few seconds). Resolves true once it answers,
 * false when `stopped()` became true first.
 */
export async function waitForDatabase(pool: Pingable, options: BackoffOptions = {}): Promise<boolean> {
  const { baseMs, maxMs, stopped = () => false, onRetry, sleep = (ms) => new Promise<void>((resolve) => setTimeout(resolve, ms)) } = options;
  for (let attempt = 1; !stopped(); attempt += 1) {
    if (await pingDatabase(pool)) return true;
    const delay = backoffDelay(attempt, baseMs, maxMs);
    onRetry?.(attempt, delay);
    await sleep(delay);
  }
  return false;
}

/** Runs `fn` in a transaction on one pooled connection; rolls back on any error. */
export async function withTransaction<T>(pool: Pool, fn: (client: PoolClient) => Promise<T>): Promise<T> {
  const client = await pool.connect();
  try {
    await client.query('BEGIN');
    const result = await fn(client);
    await client.query('COMMIT');
    return result;
  } catch (error) {
    await client.query('ROLLBACK').catch(() => undefined);
    throw error;
  } finally {
    client.release();
  }
}
