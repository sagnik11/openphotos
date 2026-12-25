// The Better Auth instance. Every security-relevant option is set explicitly here, even where
// it matches Better Auth's default, so a change of defaults in a future release cannot change
// behaviour silently. README "Security design" explains each choice.
import { betterAuth, type BetterAuthOptions, type BetterAuthPlugin } from 'better-auth';
import { admin } from 'better-auth/plugins/admin';
import type pg from 'pg';
import { ac, roles } from './access.ts';
import { CLIENT_IP_HEADER } from './client-ip.ts';
import type { Config } from './config.ts';
import { connectPlugins, type ConnectDeps } from './connect.ts';
import { uuidv7 } from './ids.ts';
import { hashPassword, verifyPassword } from './password.ts';
import { passkeyPlugins } from './passkeys.ts';
import { openphotos } from './plugin.ts';
import { MAX_LENGTH, MIN_LENGTH } from './policy.ts';
import { READ_ROUTES, readLimit } from './read-limit.ts';
import { accountSchema, adminSchema, rateLimitSchema, sessionSchema, userSchema, verificationSchema } from './schema.ts';

export const BASE_PATH = '/api/auth';
export const SESSION_COOKIE = 'session_token';

/** `__Host-openphotos.session_token` with secure cookies, `openphotos.session_token` without. */
export function cookiePrefix(config: Pick<Config, 'cookieSecure'>): string {
  return config.cookieSecure ? '__Host-openphotos' : 'openphotos';
}

export function sessionCookieName(config: Pick<Config, 'cookieSecure'>): string {
  return `${cookiePrefix(config)}.${SESSION_COOKIE}`;
}

export interface AuthDeps {
  config: Config;
  pool: pg.Pool;
  setupToken: string;
  /** Extra plugins (tests). */
  plugins?: BetterAuthPlugin[];
  fetchClient?: ConnectDeps['fetchClient'];
}

export function authOptions({ config, pool, setupToken, plugins = [], fetchClient }: AuthDeps) {
  const day = 24 * 60 * 60;
  return {
    appName: 'OpenPhotos',
    baseURL: config.publicUrl,
    basePath: BASE_PATH,
    secret: config.secret,
    // Origins allowed to make cookie-bearing state-changing requests (Better Auth's origin check)
    // and to appear in callback URLs. The public URL is always one.
    trustedOrigins: [config.publicUrl, ...config.trustedOrigins],
    database: pool,
    telemetry: { enabled: false },
    user: {
      ...userSchema,
      changeEmail: { enabled: false },
      deleteUser: { enabled: false },
    },
    session: {
      ...sessionSchema,
      // Sliding expiry: the row's expires_at moves to now + idle days at most once a day, when
      // the client posts to /get-session. The absolute lifetime is enforced by the hook below and
      // by FastAPI.
      expiresIn: config.sessionIdleDays * day,
      updateAge: day,
      // GET /get-session only reads: when the expiry is due to move, it says so (`needsRefresh`)
      // and the client sends POST /get-session after it has its answer.
      deferSessionRefresh: true,
      // "Fresh" = signed in within the last 12 hours; required for owner and admin routes and
      // for adding and removing passkeys, as the Python server required for owner routes.
      freshAge: config.elevatedSessionHours * 60 * 60,
      // No session data in cookies: every request reads the session row, so disabling a user or
      // revoking a session takes effect immediately.
      cookieCache: { enabled: false },
    },
    account: {
      ...accountSchema,
      accountLinking: { enabled: false },
    },
    verification: verificationSchema,
    emailAndPassword: {
      enabled: true,
      // No open registration: accounts come from first-run setup and invite links only.
      disableSignUp: true,
      requireEmailVerification: false,
      // Better Auth counts UTF-16 units; the policy (src/policy.ts) is authoritative and counts
      // code points after NFKC. These bounds only stop absurd inputs early.
      minPasswordLength: MIN_LENGTH,
      maxPasswordLength: MAX_LENGTH * 4,
      password: { hash: hashPassword, verify: verifyPassword },
      revokeSessionsOnPasswordReset: true,
    },
    rateLimit: {
      enabled: config.rateLimitEnabled,
      // Counters live in Postgres (rate_limits), like the old auth_throttle table: they survive
      // restarts and are shared by every auth process.
      storage: 'database',
      ...rateLimitSchema,
      window: 60,
      max: 100,
      customRules: {
        '/sign-in/*': { window: 60, max: 5 },
        '/change-password': { window: 60, max: 5 },
        // Counted in this process instead (src/read-limit.ts).
        ...Object.fromEntries(READ_ROUTES.map((route) => [route, false as const])),
      },
    },
    advanced: {
      // The __Host- prefix is applied through cookiePrefix below. Better Auth's own secure prefix
      // is __Secure-, which still lets a sibling subdomain set the cookie with a Domain attribute.
      useSecureCookies: false,
      cookiePrefix: cookiePrefix(config),
      defaultCookieAttributes: { secure: config.cookieSecure, httpOnly: true, sameSite: 'lax', path: '/' },
      crossSubDomainCookies: { enabled: false },
      // Set by the HTTP server from the socket and trusted proxies only (src/client-ip.ts).
      ipAddress: { ipAddressHeaders: [CLIENT_IP_HEADER] },
      // joins: a session is read with its user in one statement, not two. The database may be far away.
      database: { generateId: () => uuidv7(), joins: true },
      disableCSRFCheck: false,
      disableOriginCheck: false,
    },
    // Belt and braces: the HTTP allowlist (src/guard.ts) already makes these unreachable.
    disabledPaths: ['/sign-up/email', '/request-password-reset', '/reset-password', '/verify-password', '/delete-user', '/change-email', '/token'],
    // Where a request to connect an app ends when it cannot be answered to the app (src/connect.ts).
    onAPIError: { errorURL: `${config.publicUrl}/connect` },
    databaseHooks: {
      session: {
        create: {
          // Absolute lifetime from the start, in case OPENPHOTOS_SESSION_MAX_DAYS is set below the
          // idle expiry: a new session never outlives now + max days.
          async before(data) {
            const expiresAt = (data as { expiresAt?: Date }).expiresAt;
            const cap = new Date(Date.now() + config.sessionMaxDays * day * 1000);
            if (expiresAt instanceof Date && expiresAt > cap) return { data: { ...data, expiresAt: cap } };
          },
        },
        update: {
          // Absolute lifetime: a refresh never moves expires_at past created_at + max days.
          async before(data, ctx) {
            const createdAt = ctx?.context.session?.session.createdAt;
            const expiresAt = (data as { expiresAt?: Date }).expiresAt;
            if (!createdAt || !(expiresAt instanceof Date)) return;
            const cap = new Date(new Date(createdAt).getTime() + config.sessionMaxDays * day * 1000);
            if (expiresAt > cap) return { data: { ...data, expiresAt: cap } };
          },
        },
      },
    },
    plugins: [
      admin({
        ac,
        roles,
        defaultRole: 'member',
        adminRoles: ['owner'],
        bannedUserMessage: 'This account has been disabled.',
        schema: adminSchema,
      }),
      openphotos({ config, pool, setupToken }),
      ...passkeyPlugins({ config, pool }),
      ...connectPlugins({ config, pool, fetchClient }),
      readLimit({ basePath: BASE_PATH, enabled: config.rateLimitEnabled }),
      ...plugins,
    ],
  } satisfies BetterAuthOptions;
}

export function createAuth(deps: AuthDeps) {
  return betterAuth(authOptions(deps));
}

export type Auth = ReturnType<typeof createAuth>;

/**
 * Asks Better Auth to compare the tables and columns it needs with the database (read-only; it
 * never migrates). Resolves when they match; rejects with a `SCHEMA_MISMATCH` error naming what
 * is missing, or with the connection error.
 */
export async function checkSchema(auth: Auth): Promise<void> {
  const context = await auth.$context;
  await context.checkSchema?.();
}

export function isSchemaMismatch(error: unknown): boolean {
  return typeof error === 'object' && error !== null && (error as { code?: unknown }).code === 'SCHEMA_MISMATCH';
}
