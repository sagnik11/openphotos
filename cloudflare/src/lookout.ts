// A look at the job queue in Postgres, from the Worker: whether something is due that a sleeping
// worker container should be started for. The Cron Trigger's safety net (src/containers.ts,
// WorkerContainer): it reads one row and starts no container. The rules of the queue are
// server/src/openphotos/jobs/queue.py's.
//
// `pg` over cloudflare:sockets, straight to the database like the containers do (port 5432; not
// Hyperdrive, which is one more thing to set up). Workers verify the server's certificate and host
// name on every TLS connection, against the public authorities, which is what the URL's
// sslmode=verify-full asks for. A private CA (sslrootcert) is not possible here.

import { Client, type ClientConfig } from 'pg';

const TIMEOUT_MS = 10_000;

/** What the worker said when it went to sleep; the defaults look at everything. */
export interface Lookup {
  /** Stages the worker has handlers for. Jobs of others would start it for nothing. */
  stages?: string[];
  /** Due jobs of these stages may wait `patienceSeconds` (housekeeping, server/ jobs/periodic.py). */
  patientStages?: string[];
  patienceSeconds?: number;
}

/**
 * From OPENPHOTOS_DATABASE_URL, usually in SQLAlchemy's form (`postgresql+psycopg://`). Its
 * parameters are libpq's; only sslmode=disable means something here, TLS is verified otherwise.
 */
export function connectionConfig(databaseUrl: string): ClientConfig {
  const url = databaseUrl.trim().replace(/^postgres(ql)?(\+[a-z0-9]+)?:\/\//i, 'postgresql://');
  if (!url.startsWith('postgresql://')) throw new Error('OPENPHOTOS_DATABASE_URL is not a postgresql:// URL');
  const [address, parameters] = url.split('?', 2);
  return {
    connectionString: address,
    ssl: new URLSearchParams(parameters).get('sslmode') !== 'disable',
    connectionTimeoutMillis: TIMEOUT_MS,
    query_timeout: TIMEOUT_MS,
    application_name: 'openphotos-edge',
  };
}

const DUE = `
SELECT EXISTS (
  SELECT 1 FROM jobs
  WHERE ($1::text[] IS NULL OR stage = ANY($1::text[]))
    AND ((status = 'queued' AND run_after <= now() - CASE
            WHEN stage = ANY($2::text[]) THEN make_interval(secs => $3::float8) ELSE interval '0' END)
      OR (status = 'running' AND lease_expires_at < now()))
) AS due`;

/** Whether a job is due, or the worker that ran one is gone. Throws when the database does not answer. */
export async function workIsDue(databaseUrl: string, lookup: Lookup = {}): Promise<boolean> {
  const client = new Client(connectionConfig(databaseUrl));
  // Without a listener, a connection that breaks between two awaits is an uncaught error; so is the
  // pending read of a Workers socket when end() closes it.
  client.on('error', () => {});
  try {
    await client.connect();
    const { rows } = await client.query<{ due: boolean }>(DUE, [
      lookup.stages ?? null,
      lookup.patientStages ?? [],
      lookup.patienceSeconds ?? 0,
    ]);
    return rows[0]?.due === true;
  } finally {
    // Not waited for longer than this: on a connection that never came up, end() may not settle.
    await Promise.race([client.end().catch(() => {}), new Promise((resolve) => setTimeout(resolve, 1_000))]);
  }
}
