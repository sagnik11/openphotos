// "Forgot password?": a single-use reset link by mail, for anybody who has an account.
//
// Whoever asks is not signed in, so nothing here may tell whether an address has an account:
//
// * One statement does the same for every address: it counts the request, looks the address up and
//   queues exactly one job for the worker. For an unknown address, a disabled account and an account
//   that has had its mails for this hour, the job is empty and the worker does nothing with it. So the
//   worker of a server where it sleeps (OPENPHOTOS_WORKER_SLEEP) is started, and stays up, just the
//   same: whether it runs can be seen from outside (/api/health/worker).
// * The answer waits for the next whole second, so what little longer the insert of a link
//   takes does not show. No database connection is held meanwhile.
//
// A request changes nothing for the person: sessions, the password and other links stay. That
// includes the links asked for earlier: if a new request ended them, anybody could keep a person
// from ever using one. They end after an hour, or when any of them is used (src/plugin.ts).
//
// The mail is written and sent by the server's worker (server/src/openphotos/auth/mail.py), which
// alone knows the SMTP password. The token is in the job's payload until the job ends.
import { createHmac } from 'node:crypto';
import type { Queryable } from './db.ts';
import { uuidv7 } from './ids.ts';
import { hashToken, newToken } from './tokens.ts';

/** How long a link works, and the time the limits count over. */
export const FORGOT_SECONDS = 60 * 60;

/**
 * Requests per client address in that time. The window also keeps the counters of accounts alive:
 * Better Auth deletes rows of rate_limits that are older than the longest window of its rules.
 */
export const REQUESTS_PER_ADDRESS = 10;

/**
 * Mails per account in that time. The links live as long, so the limit locks nobody out: whoever
 * has had three mails has a link that works.
 */
export const MAILS_PER_ACCOUNT = 3;

/** The worker's stage for mails about an account, and the channel it listens on (server/, jobs/queue.py). */
const STAGE = 'account-email';
const CHANNEL = 'openphotos_jobs';
/** `PRIORITY_FRESH` and `MAX_ATTEMPTS` there. */
const PRIORITY = 10;
const ATTEMPTS = 3;

/** Tells the edge on Cloudflare to start the worker (server/, jobs/wake.py; cloudflare/src/edge.ts). */
export const WAKE_HEADER = 'x-openphotos-wake-worker';

const STEP_MS = 1000;

/** Resolves at the next whole second since `startedAt`. */
export async function evenly(startedAt: number, now: () => number = () => performance.now()): Promise<void> {
  const passed = now() - startedAt;
  const wait = Math.max(1, Math.ceil(passed / STEP_MS)) * STEP_MS - passed;
  await new Promise<void>((resolve) => setTimeout(resolve, wait));
}

/** Every job needs a library: the oldest one, whoever the mail is for, and none before there is any. */
const LIBRARY = 'SELECT id FROM libraries ORDER BY created_at, id LIMIT 1';

const ASK = `
WITH counted AS (
  INSERT INTO rate_limits AS r (id, key, count, last_request) VALUES ($1::uuid, $2::text, 1, $3::bigint)
  ON CONFLICT (key) DO UPDATE SET
    count = CASE WHEN r.last_request <= $3::bigint - $4::int * 1000 THEN 1 ELSE r.count + 1 END,
    last_request = CASE WHEN r.last_request <= $3::bigint - $4::int * 1000 THEN $3::bigint ELSE r.last_request END
  RETURNING r.count AS n
), library AS (${LIBRARY}),
person AS (
  SELECT id, role, banned FROM users WHERE email = $5::text
), link AS (
  INSERT INTO invites (id, token_hash, created_by, role, purpose, user_id, created_at, expires_at)
  SELECT $6::uuid, $7::bytea, person.id, person.role, 'reset', person.id, now(), now() + make_interval(secs => $4::int)
  FROM person, counted, library WHERE NOT person.banned AND counted.n <= ${MAILS_PER_ACCOUNT}
  RETURNING id
), job AS (
  INSERT INTO jobs (id, library_id, stage, status, priority, payload, max_attempts, run_after, created_at, updated_at)
  SELECT $8::uuid, library.id, '${STAGE}', 'queued', ${PRIORITY},
    CASE WHEN link.id IS NULL THEN '{}'::jsonb
         ELSE jsonb_build_object('kind', 'reset', 'invite_id', link.id::text, 'reset_token', $9::text) END,
    ${ATTEMPTS}, now(), now(), now()
  FROM library LEFT JOIN link ON true
  RETURNING stage
), noted AS (
  INSERT INTO audit_log (id, action, target, detail)
  SELECT $10::uuid, 'user.forgot_password', (SELECT person.id::text FROM person),
    jsonb_strip_nulls(jsonb_build_object('ip', $11::text, 'result', CASE
      WHEN EXISTS (SELECT 1 FROM link) THEN 'mail_queued'
      WHEN NOT EXISTS (SELECT 1 FROM person) THEN 'no_account'
      WHEN (SELECT person.banned FROM person) THEN 'account_disabled'
      ELSE 'too_many' END))
)
SELECT pg_notify('${CHANNEL}', stage) FROM job`;

/**
 * Somebody asked for a link for this address. One statement, so one transaction: the link exists if
 * and only if its mail is queued. Tells the caller nothing.
 */
export async function askForLink(db: Queryable, { email, ip, secret }: { email: string; ip?: string; secret: string }): Promise<void> {
  const address = email.trim().toLowerCase();
  const token = newToken();
  // Keyed, so the table does not list the addresses that strangers typed in.
  const counter = createHmac('sha256', secret).update(`forgot-password\0${address}`).digest('base64url');
  await db.query(ASK, [
    uuidv7(),
    `forgot-password|${counter}`,
    Date.now(),
    FORGOT_SECONDS,
    address,
    uuidv7(),
    hashToken(token),
    uuidv7(),
    token,
    uuidv7(),
    ip ?? null,
  ]);
}

/** Queues the "Your password was changed" mail, in the transaction that changes it. */
export async function queueChangedMail(db: Queryable, userId: string): Promise<void> {
  await db.query(
    `WITH job AS (
       INSERT INTO jobs (id, library_id, stage, status, priority, payload, max_attempts, run_after, created_at, updated_at)
       SELECT $1::uuid, library.id, '${STAGE}', 'queued', ${PRIORITY},
         jsonb_build_object('kind', 'changed', 'user_id', $2::text,
           'changed_at', to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI')), ${ATTEMPTS}, now(), now(), now()
       FROM (${LIBRARY}) library
       RETURNING stage
     )
     SELECT pg_notify('${CHANNEL}', stage) FROM job`,
    [uuidv7(), userId],
  );
}
