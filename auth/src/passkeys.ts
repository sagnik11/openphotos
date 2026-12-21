// Passkeys (OP-012): Better Auth's passkey plugin (@better-auth/passkey, WebAuthn through
// @simplewebauthn/server) plus the OpenPhotos rules around it.
//
// - Relying party: rpID and the accepted origins come from configuration only
//   (OPENPHOTOS_PASSKEY_RP_ID, OPENPHOTOS_PASSKEY_ORIGINS; default: the public URL), so a request
//   cannot choose what it is verified against.
// - Discoverable credentials and user verification are required: a passkey alone signs the user
//   in, so it must prove possession and the user's PIN or biometric, not only presence.
// - Adding a passkey needs a fresh session (the plugin's own rule, Better Auth freshAge = 12 h);
//   removing one needs a fresh session too (our rule), so a stolen older session cannot strip a
//   user's passkeys. Renaming needs any session.
// - Registration never starts a new session (`createSession` is refused): it would otherwise
//   reset the 12-hour freshness window without a sign-in.
// - Passkey sign-in goes through Better Auth's session creation, so the admin plugin refuses
//   disabled (banned) users there exactly as for passwords.
// - Audit: passkey added, renamed, removed; sign-in success and failure (method "passkey").
import { passkey } from '@better-auth/passkey';
import type { BetterAuthPlugin } from 'better-auth';
import { createAuthMiddleware, getSessionFromCtx, isAPIError } from 'better-auth/api';
import type pg from 'pg';
import { audit } from './audit.ts';
import { clientIp } from './client-ip.ts';
import type { Config } from './config.ts';
import { apiError, errors } from './errors.ts';
import { passkeySchema } from './schema.ts';

/** Passkey routes reachable over HTTP (merged into the allowlist, src/guard.ts). */
export const PASSKEY_ROUTES: Record<string, string[]> = {
  '/passkey/generate-register-options': ['GET'],
  '/passkey/verify-registration': ['POST'],
  '/passkey/generate-authenticate-options': ['GET'],
  '/passkey/verify-authentication': ['POST'],
  '/passkey/list-user-passkeys': ['GET'],
  '/passkey/update-passkey': ['POST'],
  '/passkey/delete-passkey': ['POST'],
};

/** Longest passkey name accepted (the plugin itself has no limit). */
export const PASSKEY_NAME_MAX = 64;

type HookCtx = Parameters<Parameters<typeof createAuthMiddleware>[0]>[0];

interface SessionInfo {
  session: { createdAt: Date | string };
  user: { id: string };
}

function checkName(body: Record<string, unknown>): void {
  if (body.name === undefined) return;
  if (typeof body.name !== 'string' || body.name.trim().length > PASSKEY_NAME_MAX) {
    throw apiError('BAD_REQUEST', 'INVALID_PASSKEY_NAME', `A passkey name has at most ${PASSKEY_NAME_MAX} characters.`);
  }
}

function ipOf(ctx: HookCtx): string | undefined {
  return clientIp(ctx.request?.headers ?? ctx.headers);
}

function errorCode(returned: unknown): string | undefined {
  return isAPIError(returned) ? (returned.body as { code?: string } | undefined)?.code : undefined;
}

/** The OpenPhotos rules and audit entries around the passkey plugin's routes. */
export function passkeyRules({ config, pool }: { config: Config; pool: pg.Pool }) {
  const freshMs = config.elevatedSessionHours * 3600 * 1000;

  async function sessionOf(ctx: HookCtx): Promise<SessionInfo | null> {
    return (await getSessionFromCtx(ctx as never)) as SessionInfo | null;
  }

  return {
    id: 'openphotos-passkeys',
    rateLimit: [
      // Signing in with a passkey: as strict as password sign-in.
      { pathMatcher: (path: string) => path === '/passkey/verify-authentication', window: 60, max: 5 },
      // Challenges are stored rows (verifications, 5 minutes); keep their creation bounded.
      {
        pathMatcher: (path: string) => path === '/passkey/generate-authenticate-options' || path === '/passkey/generate-register-options',
        window: 60,
        max: 10,
      },
    ],
    hooks: {
      before: [
        {
          matcher: (ctx) => ctx.path === '/passkey/verify-registration',
          handler: createAuthMiddleware(async (ctx) => {
            const body = (ctx.body ?? {}) as Record<string, unknown>;
            if (body.createSession !== undefined && body.createSession !== false) {
              throw apiError('BAD_REQUEST', 'CREATE_SESSION_NOT_ALLOWED', 'Adding a passkey does not start a new session.');
            }
            checkName(body);
          }),
        },
        {
          matcher: (ctx) => ctx.path === '/passkey/update-passkey',
          handler: createAuthMiddleware(async (ctx) => {
            checkName((ctx.body ?? {}) as Record<string, unknown>);
          }),
        },
        {
          matcher: (ctx) => ctx.path === '/passkey/delete-passkey',
          handler: createAuthMiddleware(async (ctx) => {
            const session = await sessionOf(ctx);
            if (!session) throw errors.unauthorized();
            if (Date.now() - new Date(session.session.createdAt).getTime() >= freshMs) throw errors.notFresh();
          }),
        },
      ],
      after: [
        {
          matcher: (ctx) => ctx.path === '/passkey/verify-registration',
          handler: createAuthMiddleware(async (ctx) => {
            const returned = ctx.context.returned as { id?: string; userId?: string; deviceType?: string; backedUp?: boolean } | undefined;
            if (isAPIError(returned) || !returned?.id || !returned.userId) return;
            await audit(pool, 'passkey.add', {
              actorId: returned.userId,
              target: returned.userId,
              detail: { passkey_id: returned.id, device_type: returned.deviceType ?? null, backed_up: returned.backedUp ?? null, ip: ipOf(ctx) },
            });
          }),
        },
        {
          matcher: (ctx) => ctx.path === '/passkey/update-passkey' || ctx.path === '/passkey/delete-passkey',
          handler: createAuthMiddleware(async (ctx) => {
            if (isAPIError(ctx.context.returned)) return;
            const user = ctx.context.session?.user as { id: string } | undefined;
            const id = (ctx.body as { id?: unknown } | undefined)?.id;
            if (!user || typeof id !== 'string') return;
            const action = ctx.path === '/passkey/delete-passkey' ? 'passkey.remove' : 'passkey.rename';
            await audit(pool, action, { actorId: user.id, target: user.id, detail: { passkey_id: id, ip: ipOf(ctx) } });
          }),
        },
        {
          matcher: (ctx) => ctx.path === '/passkey/verify-authentication',
          handler: createAuthMiddleware(async (ctx) => {
            const returned = ctx.context.returned;
            const ip = ipOf(ctx);
            if (isAPIError(returned)) {
              // Who the credential belongs to, if it is known; the client learns nothing from this.
              const credentialId = (ctx.body as { response?: { id?: unknown } } | undefined)?.response?.id;
              const found =
                typeof credentialId === 'string' && credentialId.length <= 1024
                  ? await pool.query<{ user_id: string }>('SELECT user_id FROM passkeys WHERE credential_id = $1', [credentialId])
                  : null;
              await audit(pool, 'auth.login.failure', {
                target: found?.rows[0]?.user_id ?? null,
                detail: { reason: errorCode(returned) === 'BANNED_USER' ? 'account_disabled' : 'passkey_rejected', method: 'passkey', ip },
              });
              return;
            }
            const userId = ctx.context.newSession?.user.id;
            if (userId) await audit(pool, 'auth.login.success', { actorId: userId, target: userId, detail: { ip, method: 'passkey' } });
          }),
        },
      ],
    },
  } satisfies BetterAuthPlugin;
}

/** The passkey plugin configured for this instance, and the OpenPhotos rules around it. */
export function passkeyPlugins(deps: { config: Config; pool: pg.Pool }) {
  return [
    passkey({
      rpID: deps.config.passkeyRpId,
      rpName: 'OpenPhotos',
      origin: deps.config.passkeyOrigins,
      authenticatorSelection: { residentKey: 'required', userVerification: 'required' },
      schema: passkeySchema,
    }),
    passkeyRules(deps),
  ];
}
