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
  OPENPHOTOS_CIPHERTEXT_CACHE_BYTES?: string;
  OPENPHOTOS_DB_POOL_SIZE?: string;
  OPENPHOTOS_DB_MAX_OVERFLOW?: string;
  /** Instance type of the worker container (standard-1 to standard-4; default standard-4). */
  OPENPHOTOS_WORKER_INSTANCE?: string;
  /** Any new value restarts every container at the next request or cron run (src/containers.ts). */
  OPENPHOTOS_RESTART?: string;

  // --- secrets ---
  /** The recovery kit from `openphotos keys init`. api and worker only, never auth. */
  OPENPHOTOS_MASTER_KEY?: string;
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

/**
 * The container port is reachable only through its Durable Object, which only this Worker calls,
 * and the Worker sets X-Forwarded-For itself from CF-Connecting-IP (client copies are dropped). So
 * the services trust X-Forwarded-For from any peer: the peer is always Cloudflare's container
 * proxy, whose address is not documented. (compose.yml trusts the Caddy proxy's fixed address.)
 */
const TRUST_EDGE_FORWARDED_FOR = { OPENPHOTOS_FORWARDED_ALLOW_IPS: '*' };

const COMMON = { OPENPHOTOS_ENVIRONMENT: 'production', OPENPHOTOS_LOG_FORMAT: 'json' };

/** compose.yml service `auth`. No master key: the auth service never needs it. */
export function authEnv(env: Env): ContainerEnv {
  return {
    ...COMMON,
    ...TRUST_EDGE_FORWARDED_FOR,
    ...pick(env, [...DATABASE, 'BETTER_AUTH_SECRET', 'OPENPHOTOS_PUBLIC_URL', 'OPENPHOTOS_SETUP_TOKEN']),
  };
}

/** compose.yml service `api`. */
export function apiEnv(env: Env): ContainerEnv {
  return {
    ...COMMON,
    ...TRUST_EDGE_FORWARDED_FOR,
    // Ciphertext cache of thumbnails on the container's ephemeral disk (the image creates the
    // directory, owned by the service user). It is lost on restart, which is fine for a cache.
    // standard-2 has 12 GB of disk; the image takes about 2 of it.
    OPENPHOTOS_CIPHERTEXT_CACHE_DIR: '/var/cache/openphotos',
    OPENPHOTOS_CIPHERTEXT_CACHE_BYTES: '2147483648',
    ...pick(env, [...DATABASE, 'BETTER_AUTH_SECRET', 'OPENPHOTOS_MASTER_KEY', 'OPENPHOTOS_CIPHERTEXT_CACHE_BYTES', ...SHARING_AND_MAIL]),
  };
}

/** Port of the worker's health endpoint (GET /healthz), pinged by the Cron Trigger. */
export const WORKER_HEALTH_PORT = 8081;

/**
 * Instance types the worker may run on (vCPU / memory / disk): standard-1 1/2 / 4 GiB / 8 GB,
 * standard-2 1 / 6 GiB / 12 GB, standard-3 2 / 8 GiB / 16 GB, standard-4 4 / 12 GiB / 20 GB. The
 * worker runs around the clock, so this is the main cost lever (docs/deploy-cloudflare.md, "Costs").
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

/** compose.yml service `worker`. */
export function workerEnv(env: Env): ContainerEnv {
  return {
    ...COMMON,
    OPENPHOTOS_WORKER_MAX_CONCURRENCY: String(WORKER_INSTANCES[workerInstance(env)]),
    // Decrypted video and large originals while they are processed. On Compose this is a RAM tmpfs;
    // here it is the container's ephemeral disk (20 GB on standard-4), wiped when the instance
    // stops. A transcode needs about twice the original's size.
    OPENPHOTOS_SCRATCH_DIR: '/tmp/openphotos-scratch',
    OPENPHOTOS_WORKER_HEALTH_PORT: String(WORKER_HEALTH_PORT),
    ...pick(env, [...DATABASE, 'OPENPHOTOS_MASTER_KEY', 'OPENPHOTOS_WORKER_MAX_CONCURRENCY', ...SHARING_AND_MAIL]),
  };
}
