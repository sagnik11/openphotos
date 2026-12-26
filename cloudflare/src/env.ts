// The Worker's bindings, vars and secrets, and the environment each container gets from them.
//
// Secrets are set with `wrangler secret put NAME` (or in the dashboard, Worker > Settings >
// Variables and Secrets); vars come from wrangler.jsonc and from `--var` in the deploy workflow.
// docs/deploy-cloudflare.md lists them all. compose.yml is the reference for what each service
// needs; the differences on Cloudflare are commented below.

import type { ApiContainer, AuthContainer, WorkerContainer } from './containers';

export interface Env {
  /** Workers Static Assets: the Vite build (../dist). */
  ASSETS: Fetcher;
  AUTH: DurableObjectNamespace<AuthContainer>;
  API: DurableObjectNamespace<ApiContainer>;
  WORKER: DurableObjectNamespace<WorkerContainer>;

  // --- vars (wrangler.jsonc, `--var` in .github/workflows/deploy-cloudflare.yml) ---
  /** https://photos.example.com: links in mails and invites, cookie and passkey origin. */
  OPENPHOTOS_PUBLIC_URL?: string;
  OPENPHOTOS_MEMBERS_CAN_INVITE?: string;
  OPENPHOTOS_WORKER_MAX_CONCURRENCY?: string;
  /** Per process (api, worker): default 5 and 5, so at most 10 connections each (api 11 with LISTEN). */
  OPENPHOTOS_DB_POOL_SIZE?: string;
  OPENPHOTOS_DB_MAX_OVERFLOW?: string;
  /** The auth service's pool (default 5). */
  OPENPHOTOS_AUTH_DB_POOL_MAX?: string;
  /** Instance type of the worker container (standard-1 to standard-4; default standard-4). */
  OPENPHOTOS_WORKER_INSTANCE?: string;
  /** This deployment's version (wrangler.jsonc, version_metadata). */
  CF_VERSION_METADATA?: WorkerVersionMetadata;
  /** "on" (default): the worker container stops when idle. "off": it runs all the time. */
  OPENPHOTOS_WORKER_SLEEP?: string;
  /** Minutes without a job before it stops (default 10). */
  OPENPHOTOS_WORKER_IDLE_MINUTES?: string;
  /** While it sleeps, it is started for the recurring jobs at most this often (default 60). */
  OPENPHOTOS_WORKER_WAKE_MINUTES?: string;
  /**
   * Where the containers run: enam, wnam, weur, eeur, apac, apac-ne, apac-se or oc
   * (src/placement.ts). Unset: wherever Cloudflare puts them, usually near the first visitor.
   */
  OPENPHOTOS_SERVER_LOCATION?: string;
  /** Any new value restarts every container at the next request or cron run (src/containers.ts). */
  OPENPHOTOS_RESTART?: string;
  // Server settings passed on as they are (server/README.md has the accepted values; a container
  // refuses to start on a value outside them). Unset: the server's default.
  /** api and worker (default 30). */
  OPENPHOTOS_TRASH_RETENTION_DAYS?: string;
  /** ZIP downloads, api (default 10000 files; links valid 300 seconds). */
  OPENPHOTOS_DOWNLOAD_MAX_FILES?: string;
  OPENPHOTOS_DOWNLOAD_LINK_SECONDS?: string;
  /** Deep zoom, worker: "on" (default) or "off", and its limits. */
  OPENPHOTOS_TILES?: string;
  OPENPHOTOS_TILES_MIN_LONG_EDGE?: string;
  OPENPHOTOS_TILES_MAX_TILES?: string;
  OPENPHOTOS_TILES_TIMEOUT_SECONDS?: string;
  OPENPHOTOS_TILES_SECONDS_PER_MP?: string;
  OPENPHOTOS_TILES_BACKFILL_BATCH?: string;
  OPENPHOTOS_TILES_BACKFILL_INTERVAL_MINUTES?: string;
  /** Smart search, people and text in photos, api and worker: "on" (default) or "off" (then nothing of it exists).
   *  "on" lets the owner turn on text in photos; it is off until then. */
  OPENPHOTOS_SMART_SEARCH?: string;
  OPENPHOTOS_FACES?: string;
  OPENPHOTOS_TEXT?: string;
  OPENPHOTOS_AGENTS?: string;

  // --- secrets ---
  /** The recovery kit from `openphotos keys init`. api and worker only, never auth. */
  OPENPHOTOS_MASTER_KEY?: string;
  /** The kit of the next master key, set only while the owner rotates it (OP-067). Same services. */
  OPENPHOTOS_MASTER_KEY_NEXT?: string;
  /** PlanetScale Postgres, direct port 5432 (not the 6432 pooler: LISTEN/NOTIFY), sslmode=verify-full. */
  OPENPHOTOS_DATABASE_URL?: string;
  BETTER_AUTH_SECRET?: string;
  OPENPHOTOS_SETUP_TOKEN?: string;
  OPENPHOTOS_SMTP_HOST?: string;
  OPENPHOTOS_SMTP_PORT?: string;
  OPENPHOTOS_SMTP_USER?: string;
  OPENPHOTOS_SMTP_PASSWORD?: string;
  OPENPHOTOS_SMTP_FROM?: string;
  OPENPHOTOS_SMTP_STARTTLS?: string;
}

export type ContainerEnv = Record<string, string>;

/** Settings without which no container can work. Missing ones make /api/* answer 503. */
export function missingSettings(env: Env, service: 'auth' | 'api' | 'worker'): string[] {
  const required: (keyof Env)[] =
    service === 'auth'
      ? ['OPENPHOTOS_DATABASE_URL', 'BETTER_AUTH_SECRET', 'OPENPHOTOS_PUBLIC_URL']
      : service === 'api'
        ? ['OPENPHOTOS_DATABASE_URL', 'BETTER_AUTH_SECRET', 'OPENPHOTOS_PUBLIC_URL', 'OPENPHOTOS_MASTER_KEY']
        : ['OPENPHOTOS_DATABASE_URL', 'OPENPHOTOS_PUBLIC_URL', 'OPENPHOTOS_MASTER_KEY'];
  return required.filter((name) => !nonEmpty(env[name]));
}

function nonEmpty(value: unknown): value is string {
  return typeof value === 'string' && value.trim() !== '';
}

/** Copies the named settings that are set (empty and unset ones are left out). */
function pick(env: Env, names: readonly (keyof Env)[]): ContainerEnv {
  const out: ContainerEnv = {};
  for (const name of names) {
    const value = env[name];
    if (nonEmpty(value)) out[name] = value;
  }
  return out;
}

const DATABASE: readonly (keyof Env)[] = ['OPENPHOTOS_DATABASE_URL', 'OPENPHOTOS_DB_POOL_SIZE', 'OPENPHOTOS_DB_MAX_OVERFLOW'];
const SHARING_AND_MAIL: readonly (keyof Env)[] = [
  'OPENPHOTOS_PUBLIC_URL',
  'OPENPHOTOS_MEMBERS_CAN_INVITE',
  'OPENPHOTOS_SMTP_HOST',
  'OPENPHOTOS_SMTP_PORT',
  'OPENPHOTOS_SMTP_USER',
  'OPENPHOTOS_SMTP_PASSWORD',
  'OPENPHOTOS_SMTP_FROM',
  'OPENPHOTOS_SMTP_STARTTLS',
];
/** ZIP downloads: only the api serves them. */
const DOWNLOADS: readonly (keyof Env)[] = ['OPENPHOTOS_DOWNLOAD_MAX_FILES', 'OPENPHOTOS_DOWNLOAD_LINK_SECONDS'];
/** The api reports it on the trash page and the worker's sweep purges by it: both, or they disagree. */
const TRASH: readonly (keyof Env)[] = ['OPENPHOTOS_TRASH_RETENTION_DAYS'];
/** Deep-zoom pyramids are queued, made and backfilled by the worker only (server/, jobs/tiles.py). */
const TILES: readonly (keyof Env)[] = [
  'OPENPHOTOS_TILES',
  'OPENPHOTOS_TILES_MIN_LONG_EDGE',
  'OPENPHOTOS_TILES_MAX_TILES',
  'OPENPHOTOS_TILES_TIMEOUT_SECONDS',
  'OPENPHOTOS_TILES_SECONDS_PER_MP',
  'OPENPHOTOS_TILES_BACKFILL_BATCH',
  'OPENPHOTOS_TILES_BACKFILL_INTERVAL_MINUTES',
];

/** The api answers for them and the worker computes for them: both, or they disagree. */
const ML: readonly (keyof Env)[] = ['OPENPHOTOS_SMART_SEARCH', 'OPENPHOTOS_FACES', 'OPENPHOTOS_TEXT'];

/** Connected apps: the auth service signs people in for them and the api answers them. */
const AGENTS: readonly (keyof Env)[] = ['OPENPHOTOS_AGENTS'];

/** When the worker sleeps and is woken (server/, "Sleeping when idle"): only the worker decides. */
const SLEEP: readonly (keyof Env)[] = ['OPENPHOTOS_WORKER_IDLE_MINUTES', 'OPENPHOTOS_WORKER_WAKE_MINUTES'];

/** Whether the worker container stops when idle: yes, unless OPENPHOTOS_WORKER_SLEEP is "off". */
export function workerSleeps(env: Env): boolean {
  const wanted = env.OPENPHOTOS_WORKER_SLEEP?.trim();
  if (wanted && wanted !== 'on' && wanted !== 'off') console.error(`OPENPHOTOS_WORKER_SLEEP=${wanted} is not on or off; using on`);
  return wanted !== 'off';
}

/**
 * The api and the auth service mark responses to requests that queued a job, the worker agrees to
 * stop when idle. Off is the server's default and left out, so the containers then start exactly as
 * they did before.
 */
const sleepMode = (env: Env): ContainerEnv => (workerSleeps(env) ? { OPENPHOTOS_WORKER_SLEEP: 'on' } : {});

/**
 * The container port is reachable only through its Durable Object, which only this Worker calls,
 * and the Worker sets X-Forwarded-For itself from CF-Connecting-IP (client copies are dropped). So
 * the services trust X-Forwarded-For from any peer: the peer is always Cloudflare's container
 * proxy, whose address is not documented. (compose.yml trusts the Caddy proxy's fixed address.)
 */
const TRUST_EDGE_FORWARDED_FOR = { OPENPHOTOS_FORWARDED_ALLOW_IPS: '*' };

/**
 * All the auth service learns of the mail settings: that the server sends mail (server/, `smtp_enabled`).
 * It queues the mail for a forgotten password; only the worker needs the SMTP password.
 */
const mailMode = (env: Env): ContainerEnv =>
  nonEmpty(env.OPENPHOTOS_SMTP_HOST) && nonEmpty(env.OPENPHOTOS_SMTP_FROM) ? { OPENPHOTOS_MAIL: 'on' } : {};

/** Never for the auth service. */
const MASTER_KEYS = ['OPENPHOTOS_MASTER_KEY', 'OPENPHOTOS_MASTER_KEY_NEXT'] as const;

const COMMON = { OPENPHOTOS_ENVIRONMENT: 'production', OPENPHOTOS_LOG_FORMAT: 'json' };

/** compose.yml service `auth`. No master key: the auth service never needs it. */
export function authEnv(env: Env): ContainerEnv {
  return {
    ...COMMON,
    ...TRUST_EDGE_FORWARDED_FOR,
    ...sleepMode(env),
    ...mailMode(env),
    // The auth service's pool: OPENPHOTOS_AUTH_DB_POOL_MAX (default 5), not the Python settings.
    ...pick(env, ['OPENPHOTOS_DATABASE_URL', 'OPENPHOTOS_AUTH_DB_POOL_MAX', 'BETTER_AUTH_SECRET', 'OPENPHOTOS_PUBLIC_URL', 'OPENPHOTOS_SETUP_TOKEN', ...AGENTS]),
  };
}

/**
 * compose.yml service `api`. OPENPHOTOS_CIPHERTEXT_CACHE_DIR stays unset on Cloudflare (no
 * persistent disk; the server's CF-2 contract), so there is no ciphertext cache.
 */
export function apiEnv(env: Env): ContainerEnv {
  return {
    ...COMMON,
    ...TRUST_EDGE_FORWARDED_FOR,
    ...sleepMode(env),
    ...workerPrice(env),
    ...pick(env, [...DATABASE, 'BETTER_AUTH_SECRET', ...MASTER_KEYS, ...SHARING_AND_MAIL, ...DOWNLOADS, ...TRASH, ...ML, ...AGENTS]),
  };
}

/**
 * Port of the worker's health endpoint (GET /healthz), pinged by the Cron Trigger. Not 8081, the
 * auth service's default; the worker listens only when OPENPHOTOS_WORKER_HEALTH_PORT is set.
 */
export const WORKER_HEALTH_PORT = 8082;

/**
 * Instance types the worker may run on (vCPU / memory / disk): standard-1 1/2 / 4 GiB / 8 GB,
 * standard-2 1 / 6 GiB / 12 GB, standard-3 2 / 8 GiB / 16 GB, standard-4 4 / 12 GiB / 20 GB. The
 * worker is the largest container, so this and how long it runs are the main cost levers
 * (docs/deploy-cloudflare.md, "Costs").
 * Each comes with job slots that fit it: one core stays free for the decoder sandbox and ffmpeg's
 * own threads. Smaller than standard-4 means less scratch space for video (about half the disk,
 * since a transcode needs twice the original) and fewer large RAW files decoded at once.
 */
export const WORKER_INSTANCES = { 'standard-1': 1, 'standard-2': 1, 'standard-3': 2, 'standard-4': 3 } as const;
export type WorkerInstance = keyof typeof WORKER_INSTANCES;

export function workerInstance(env: Env): WorkerInstance {
  const wanted = env.OPENPHOTOS_WORKER_INSTANCE?.trim();
  if (wanted && Object.hasOwn(WORKER_INSTANCES, wanted)) return wanted as WorkerInstance;
  if (wanted) console.error(`OPENPHOTOS_WORKER_INSTANCE=${wanted} is not one of ${Object.keys(WORKER_INSTANCES).join(', ')}; using standard-4`);
  return 'standard-4';
}

/**
 * What the worker container costs per second (server/, ml/prices.json), so that the server can say
 * what indexing costs and ask before it gets expensive. Not a setting: it follows the instance type.
 */
const workerPrice = (env: Env): ContainerEnv => ({ OPENPHOTOS_WORKER_PRICE: `cloudflare/${workerInstance(env)}` });

/** compose.yml service `worker`. */
export function workerEnv(env: Env): ContainerEnv {
  return {
    ...COMMON,
    OPENPHOTOS_WORKER_MAX_CONCURRENCY: String(WORKER_INSTANCES[workerInstance(env)]),
    // Decrypted video and large originals while they are processed. On Compose this is a RAM tmpfs;
    // here it is the container's ephemeral disk (20 GB on standard-4), wiped when the instance
    // stops. A transcode needs about twice the original's size. The image creates this directory
    // (uid 10001, mode 0700); each job's subdirectory is removed when the job ends.
    OPENPHOTOS_SCRATCH_DIR: '/var/lib/openphotos/scratch',
    OPENPHOTOS_WORKER_HEALTH_PORT: String(WORKER_HEALTH_PORT),
    ...sleepMode(env),
    ...workerPrice(env),
    ...pick(env, [...DATABASE, ...MASTER_KEYS, 'OPENPHOTOS_WORKER_MAX_CONCURRENCY', ...SHARING_AND_MAIL, ...TRASH, ...TILES, ...ML, ...SLEEP]),
  };
}
