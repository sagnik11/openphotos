// Postgres access. The auth service shares the server's database; Alembic (server/migrations)
// owns the schema and Better Auth never migrates it (see README "Database").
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

export function createPool(databaseUrl: string, max = 10): Pool {
  const pool = new Pool({ connectionString: toLibpqUrl(databaseUrl), max, types: typeParsers });
  // An idle connection that fails (database restart, network) is reported here; without a
  // listener Node would treat it as an unhandled error and exit. The pool replaces the client.
  pool.on('error', (error) => {
    log.error('idle database connection failed', { error: error.message });
  });
  return pool;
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
