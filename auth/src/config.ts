// Typed configuration from environment variables. Names shared with the Python server
// (OPENPHOTOS_DATABASE_URL, OPENPHOTOS_COOKIE_SECURE, OPENPHOTOS_SESSION_MAX_DAYS, ...) mean the
// same thing in both, so one env file configures both services. See README "Configuration".

import { DEFAULT_POOL_MAX, connectionOptions } from './db.ts';

export type Environment = 'development' | 'test' | 'production';

export interface Config {
  environment: Environment;
  host: string;
  port: number;
  databaseUrl: string;
  /** Most connections the auth service opens (hosted Postgres plans limit connections). */
  dbPoolMax: number;
  /** Shared with FastAPI, which verifies the session cookie signature with it. */
  secret: string;
  /** Public origin of the instance, e.g. https://photos.example.com (no path). */
  publicUrl: string;
  /** Extra origins allowed to call the auth API (e.g. the Vite dev server). */
  trustedOrigins: string[];
  cookieSecure: boolean;
  sessionIdleDays: number;
  sessionMaxDays: number;
  elevatedSessionHours: number;
  inviteTtlDays: number;
  resetLinkTtlHours: number;
  setupToken: string | null;
  setupTokenRequired: boolean;
  /** Proxies whose X-Forwarded-For is trusted for the client address. */
  forwardedAllowIps: string[];
  rateLimitEnabled: boolean;
  /** WebAuthn relying party id: the public URL's host, or a registrable suffix of it. */
  passkeyRpId: string;
  /** Origins a passkey ceremony may come from (default: the public URL). */
  passkeyOrigins: string[];
  /** Whether apps such as Claude may be connected (`OPENPHOTOS_AGENTS`; src/connect.ts). */
  agents: boolean;
  /** Whether the server sends mail (`OPENPHOTOS_MAIL`). All this service knows of the mail settings. */
  mail: boolean;
  /** Whether the worker may be asleep and has to be woken for a job (`OPENPHOTOS_WORKER_SLEEP`, on Cloudflare). */
  workerSleeps: boolean;
}

export class ConfigError extends Error {}

type Env = Record<string, string | undefined>;

function str(env: Env, name: string, fallback?: string): string {
  const value = env[name];
  if (value !== undefined && value !== '') return value;
  if (fallback !== undefined) return fallback;
  throw new ConfigError(`${name} is required`);
}

function bool(env: Env, name: string, fallback: boolean): boolean {
  const value = env[name]?.trim().toLowerCase();
  if (value === undefined || value === '') return fallback;
  if (['1', 'true', 'yes', 'on'].includes(value)) return true;
  if (['0', 'false', 'no', 'off'].includes(value)) return false;
  throw new ConfigError(`${name} must be true or false`);
}

function int(env: Env, name: string, fallback: number, min = 1): number {
  const value = env[name];
  if (value === undefined || value === '') return fallback;
  const parsed = Number(value);
  if (!Number.isInteger(parsed) || parsed < min) throw new ConfigError(`${name} must be an integer >= ${min}`);
  return parsed;
}

function list(env: Env, name: string, fallback: string[] = []): string[] {
  const value = env[name];
  if (value === undefined || value.trim() === '') return fallback;
  return value
    .split(',')
    .map((item) => item.trim())
    .filter(Boolean);
}

function origin(name: string, value: string): string {
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    throw new ConfigError(`${name} must be an absolute URL, got ${JSON.stringify(value)}`);
  }
  if (url.protocol !== 'https:' && url.protocol !== 'http:') throw new ConfigError(`${name} must start with https:// or http://`);
  if (url.pathname !== '/' || url.search || url.hash) throw new ConfigError(`${name} must be an origin without a path`);
  return url.origin;
}

// Better Auth's built-in development default; refused so a forgotten secret cannot reach use.
const KNOWN_DEFAULT_SECRETS = new Set(['better-auth-secret-12345678901234567890']);

export function loadConfig(env: Env = process.env): Config {
  const environment = str(env, 'OPENPHOTOS_ENVIRONMENT', 'development');
  if (environment !== 'development' && environment !== 'test' && environment !== 'production') {
    throw new ConfigError('OPENPHOTOS_ENVIRONMENT must be development, test or production');
  }
  const secret = str(env, 'BETTER_AUTH_SECRET');
  if (secret.length < 32 || KNOWN_DEFAULT_SECRETS.has(secret)) {
    throw new ConfigError('BETTER_AUTH_SECRET must be a random value of at least 32 characters (openssl rand -base64 32)');
  }
  const cookieSecure = bool(env, 'OPENPHOTOS_COOKIE_SECURE', true);
  if (environment === 'production' && !cookieSecure) throw new ConfigError('OPENPHOTOS_COOKIE_SECURE=false is refused in production');
  const publicUrl = origin('OPENPHOTOS_PUBLIC_URL', str(env, 'OPENPHOTOS_PUBLIC_URL', environment === 'production' ? undefined : 'http://localhost:5173'));
  if (environment === 'production' && !publicUrl.startsWith('https://')) throw new ConfigError('OPENPHOTOS_PUBLIC_URL must be https:// in production');
  const passkeyRpId = str(env, 'OPENPHOTOS_PASSKEY_RP_ID', new URL(publicUrl).hostname).toLowerCase();
  const passkeyOrigins = list(env, 'OPENPHOTOS_PASSKEY_ORIGINS', [publicUrl]).map((value) => origin('OPENPHOTOS_PASSKEY_ORIGINS', value));
  for (const allowed of passkeyOrigins) {
    // WebAuthn: the rpID must be the origin's host or a registrable suffix of it.
    const host = new URL(allowed).hostname;
    if (host !== passkeyRpId && !host.endsWith(`.${passkeyRpId}`)) {
      throw new ConfigError(`OPENPHOTOS_PASSKEY_RP_ID (${passkeyRpId}) must be the host of ${allowed} or a parent domain of it`);
    }
    if (environment === 'production' && !allowed.startsWith('https://')) throw new ConfigError('OPENPHOTOS_PASSKEY_ORIGINS must be https:// in production');
  }
  const databaseUrl = str(env, 'OPENPHOTOS_DATABASE_URL', 'postgresql://openphotos:openphotos@localhost:5432/openphotos');
  try {
    // Checks the TLS parameters (and that sslrootcert can be read) before the service starts.
    connectionOptions(databaseUrl);
  } catch (error) {
    throw new ConfigError(`OPENPHOTOS_DATABASE_URL: ${error instanceof Error ? error.message.replace(databaseUrl, '<url>') : String(error)}`);
  }
  const setupToken = env.OPENPHOTOS_SETUP_TOKEN || null;
  // At most 256: the setup route refuses longer tokens (src/plugin.ts).
  if (setupToken !== null && (setupToken.length < 16 || setupToken.length > 256)) {
    throw new ConfigError('OPENPHOTOS_SETUP_TOKEN must be 16 to 256 characters');
  }
  // OAuth needs https, or a server on the same computer.
  const { protocol, hostname } = new URL(publicUrl);
  const secureOrLocal = protocol === 'https:' || ['localhost', '127.0.0.1', '[::1]'].includes(hostname);
  return {
    environment,
    host: str(env, 'OPENPHOTOS_AUTH_HOST', '127.0.0.1'),
    port: int(env, 'OPENPHOTOS_AUTH_PORT', 8081),
    databaseUrl,
    dbPoolMax: int(env, 'OPENPHOTOS_AUTH_DB_POOL_MAX', DEFAULT_POOL_MAX),
    secret,
    publicUrl,
    trustedOrigins: list(env, 'OPENPHOTOS_TRUSTED_ORIGINS').map((value) => origin('OPENPHOTOS_TRUSTED_ORIGINS', value)),
    cookieSecure,
    sessionIdleDays: int(env, 'OPENPHOTOS_SESSION_IDLE_DAYS', 30),
    sessionMaxDays: int(env, 'OPENPHOTOS_SESSION_MAX_DAYS', 90),
    elevatedSessionHours: int(env, 'OPENPHOTOS_ELEVATED_SESSION_HOURS', 12),
    inviteTtlDays: int(env, 'OPENPHOTOS_INVITE_TTL_DAYS', 7),
    resetLinkTtlHours: int(env, 'OPENPHOTOS_RESET_LINK_TTL_HOURS', 24),
    setupToken,
    setupTokenRequired: bool(env, 'OPENPHOTOS_SETUP_TOKEN_REQUIRED', true),
    forwardedAllowIps: list(env, 'OPENPHOTOS_FORWARDED_ALLOW_IPS', ['127.0.0.1']),
    rateLimitEnabled: bool(env, 'OPENPHOTOS_RATE_LIMIT_ENABLED', true),
    passkeyRpId,
    passkeyOrigins,
    agents: bool(env, 'OPENPHOTOS_AGENTS', true) && secureOrLocal,
    mail: bool(env, 'OPENPHOTOS_MAIL', false),
    workerSleeps: bool(env, 'OPENPHOTOS_WORKER_SLEEP', false),
  };
}
