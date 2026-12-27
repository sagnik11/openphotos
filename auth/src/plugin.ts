// The OpenPhotos plugin for Better Auth: first-run setup, invite and reset links, and the hooks
// that keep the behaviour of the Python implementation (OP-011) on Better Auth's own routes
// (password policy, roles, audit log, absolute session lifetime).
import type { BetterAuthPlugin } from 'better-auth';
import { createAuthEndpoint, createAuthMiddleware, getSessionFromCtx, isAPIError, sessionMiddleware } from 'better-auth/api';
import { setSessionCookie } from 'better-auth/cookies';
import type pg from 'pg';
import * as z from 'zod';
import {
  RANK,
  attachPendingShares,
  createUser,
  deletePendingResets,
  insertLink,
  invitedTo,
  isRole,
  isUniqueViolation,
  linkUrl,
  resolveLink,
  setCredentialPassword,
  usersExist,
  voidLinksBeyondRole,
  type LinkRow,
  type Role,
} from './accounts.ts';
import { audit } from './audit.ts';
import { clientIp } from './client-ip.ts';
import type { Config } from './config.ts';
import { endConnections } from './connect.ts';
import { withTransaction } from './db.ts';
import { apiError, errors } from './errors.ts';
import { FORGOT_SECONDS, REQUESTS_PER_ADDRESS, WAKE_HEADER, askForLink, evenly, queueChangedMail } from './forgot.ts';
import { hashPassword } from './password.ts';
import { PasswordPolicyError, checkPolicy } from './policy.ts';
import { tokensEqual } from './tokens.ts';

// Serializes first-run setup across concurrent requests and processes ("op-setup"); the same
// key the Python server used.
export const SETUP_LOCK_ID = 0x6f702d7365747570n;

const emailSchema = z.email().max(320);
const nameSchema = z.string().trim().min(1).max(200);
const passwordSchema = z.string().min(1).max(4096);
const tokenSchema = z.string().min(1).max(256);

type HookCtx = Parameters<Parameters<typeof createAuthMiddleware>[0]>[0];

interface SessionUser {
  id: string;
  email: string;
  name: string;
  role?: string | null;
}

interface SessionInfo {
  session: { id: string; createdAt: Date | string; userId: string };
  user: SessionUser;
}

function enforcePolicy(password: string, email: string, name: string): void {
  try {
    checkPolicy(password, { email, name });
  } catch (error) {
    if (error instanceof PasswordPolicyError) throw apiError('BAD_REQUEST', error.code, error.message);
    throw error;
  }
}

function linkCreated(row: LinkRow, token: string, publicUrl: string) {
  return {
    id: row.id,
    purpose: row.purpose,
    role: row.role,
    token,
    link: linkUrl(publicUrl, row.purpose, token),
    expiresAt: row.expires_at.toISOString(),
  };
}

function roleOf(user: SessionUser): Role | null {
  return isRole(user.role) ? user.role : null;
}

export interface OpenPhotosPluginOptions {
  config: Config;
  pool: pg.Pool;
  /** The setup token in force for this process (generated at startup unless configured). */
  setupToken: string;
}

export function openphotos({ config, pool, setupToken }: OpenPhotosPluginOptions) {
  const freshMs = config.elevatedSessionHours * 3600 * 1000;

  function requireFresh(session: SessionInfo): void {
    if (Date.now() - new Date(session.session.createdAt).getTime() >= freshMs) throw errors.notFresh();
  }

  async function requireSession(ctx: HookCtx): Promise<SessionInfo> {
    const session = (await getSessionFromCtx(ctx as never)) as SessionInfo | null;
    if (!session) throw errors.unauthorized();
    return session;
  }

  /** Signs the new user in: a Better Auth session row plus the signed session cookie. */
  async function startSession(ctx: HookCtx, userId: string) {
    const user = await ctx.context.internalAdapter.findUserById(userId);
    if (!user) throw errors.userNotFound();
    const session = await ctx.context.internalAdapter.createSession(userId);
    await setSessionCookie(ctx as never, { session, user });
    return user;
  }

  async function me(userId: string) {
    const result = await pool.query<{ id: string; email: string; display_name: string; role: Role; created_at: Date }>(
      'SELECT id, email, display_name, role, created_at FROM users WHERE id = $1',
      [userId],
    );
    const row = result.rows[0]!;
    return {
      user: { id: row.id, email: row.email, name: row.display_name, role: row.role, createdAt: row.created_at.toISOString() },
    };
  }

  // State read in a before hook for the matching after hook of the same request.
  const previousRole = new WeakMap<object, Role>();

  // Users are disabled, never deleted, and the last owner stays: once there is one, this is settled
  // for as long as the process runs. (`/setup` looks for itself, under its lock.)
  let ownerExists = false;

  const endpoints = {
    setupStatus: createAuthEndpoint('/setup/status', { method: 'GET' }, async (ctx) => {
      ctx.setHeader('cache-control', 'no-store');
      ownerExists ||= await usersExist(pool);
      return ctx.json({ needsSetup: !ownerExists, setupTokenRequired: config.setupTokenRequired, mail: config.mail });
    }),

    /**
     * Creates the owner account and signs the owner in (the server creates the library on the
     * first request). Works only while no user exists, and needs the setup token from the auth
     * service log.
     */
    setup: createAuthEndpoint(
      '/setup',
      {
        method: 'POST',
        body: z.object({ setupToken: z.string().max(256).optional(), email: emailSchema, name: nameSchema, password: passwordSchema }),
      },
      async (ctx) => {
        const { email, name, password } = ctx.body;
        enforcePolicy(password, email, name);
        const ip = clientIp(ctx.request?.headers ?? ctx.headers);
        const passwordHash = await hashPassword(password);
        const outcome = await withTransaction(pool, async (client) => {
          // Held until commit: a second concurrent setup waits here, then sees the owner and stops.
          await client.query('SELECT pg_advisory_xact_lock($1)', [SETUP_LOCK_ID.toString()]);
          if (await usersExist(client)) return { kind: 'complete' as const };
          if (config.setupTokenRequired && !(ctx.body.setupToken && tokensEqual(setupToken, ctx.body.setupToken))) {
            await audit(client, 'setup.failure', { detail: { reason: 'invalid_setup_token', ip } });
            return { kind: 'bad-token' as const };
          }
          const created = await createUser(client, { email, name, role: 'owner', libraryAccess: 'all', passwordHash });
          await audit(client, 'setup.complete', { actorId: created.userId, target: created.userId });
          await audit(client, 'auth.login.success', { actorId: created.userId, target: created.userId, detail: { ip, method: 'setup' } });
          return { kind: 'created' as const, ...created };
        });
        if (outcome.kind === 'complete') throw apiError('CONFLICT', 'SETUP_COMPLETE', 'This server is already set up.');
        if (outcome.kind === 'bad-token') throw apiError('FORBIDDEN', 'INVALID_SETUP_TOKEN', 'The setup token is not correct.');
        await startSession(ctx, outcome.userId);
        ctx.setStatus(201);
        return ctx.json(await me(outcome.userId));
      },
    ),

    /** Single-use invite link. The token is returned once; only its SHA-256 is stored. */
    createInvite: createAuthEndpoint(
      '/invite/create',
      { method: 'POST', use: [sessionMiddleware], body: z.object({ role: z.enum(['owner', 'admin', 'member']).default('member') }) },
      async (ctx) => {
        const session = ctx.context.session as SessionInfo;
        requireFresh(session);
        const actorRole = roleOf(session.user);
        if (actorRole !== 'owner' && actorRole !== 'admin') throw errors.forbidden();
        if (actorRole !== 'owner' && ctx.body.role !== 'member') {
          throw apiError('FORBIDDEN', 'FORBIDDEN', 'Only an owner can invite owners and admins.');
        }
        const { token, row } = await withTransaction(pool, async (client) => {
          const created = await insertLink(client, {
            purpose: 'invite',
            role: ctx.body.role,
            libraryAccess: 'all', // an invite to the server; the server itself makes those for albums
            createdBy: session.user.id,
            ttlSeconds: config.inviteTtlDays * 86400,
          });
          await audit(client, 'invite.create', {
            actorId: session.user.id,
            target: created.row.id,
            detail: { role: ctx.body.role, expires_at: created.row.expires_at.toISOString(), ip: clientIp(ctx.request?.headers ?? ctx.headers) },
          });
          return created;
        });
        ctx.setHeader('cache-control', 'no-store');
        ctx.setStatus(201);
        return ctx.json(linkCreated(row, token, config.publicUrl));
      },
    ),

    /** Unused, unexpired links. Admins see member invites only; owners also see reset links. */
    listInvites: createAuthEndpoint('/invite/list', { method: 'GET', use: [sessionMiddleware] }, async (ctx) => {
      const session = ctx.context.session as SessionInfo;
      requireFresh(session);
      const actorRole = roleOf(session.user);
      if (actorRole !== 'owner' && actorRole !== 'admin') throw errors.forbidden();
      const result = await pool.query<LinkRow>(
        `SELECT id, purpose, role, created_by, user_id, created_at, expires_at, used_at FROM invites
         WHERE used_at IS NULL AND expires_at > now() ${actorRole === 'owner' ? '' : "AND purpose = 'invite' AND role = 'member'"}
         ORDER BY created_at`,
      );
      ctx.setHeader('cache-control', 'no-store');
      return ctx.json(
        result.rows.map((row) => ({
          id: row.id,
          purpose: row.purpose,
          role: row.role,
          userId: row.user_id,
          createdBy: row.created_by,
          createdAt: row.created_at.toISOString(),
          expiresAt: row.expires_at.toISOString(),
        })),
      );
    }),

    /** Revokes an unused link. Admins can only revoke member invites. */
    revokeInvite: createAuthEndpoint(
      '/invite/revoke',
      { method: 'POST', use: [sessionMiddleware], body: z.object({ id: z.uuid() }) },
      async (ctx) => {
        const session = ctx.context.session as SessionInfo;
        requireFresh(session);
        const actorRole = roleOf(session.user);
        if (actorRole !== 'owner' && actorRole !== 'admin') throw errors.forbidden();
        const revoked = await withTransaction(pool, async (client) => {
          const result = await client.query<{ id: string; purpose: string }>(
            `DELETE FROM invites WHERE id = $1 AND used_at IS NULL
             ${actorRole === 'owner' ? '' : "AND purpose = 'invite' AND role = 'member'"}
             RETURNING id, purpose`,
            [ctx.body.id],
          );
          const row = result.rows[0];
          if (row) {
            await audit(client, 'invite.revoke', {
              actorId: session.user.id,
              target: row.id,
              detail: { purpose: row.purpose, ip: clientIp(ctx.request?.headers ?? ctx.headers) },
            });
          }
          return row;
        });
        if (!revoked) throw apiError('NOT_FOUND', 'LINK_NOT_FOUND', 'No such pending link.');
        return ctx.json({ status: true });
      },
    ),

    /** Describes an invite or reset link before it is used. Needs no session. */
    inspectLink: createAuthEndpoint('/link/inspect', { method: 'POST', body: z.object({ token: tokenSchema }) }, async (ctx) => {
      const { link, target, inviter } = await resolveLink(pool, ctx.body.token, null);
      const invited = link.purpose === 'invite' ? await invitedTo(pool, link) : null;
      ctx.setHeader('cache-control', 'no-store');
      return ctx.json({
        purpose: link.purpose,
        role: link.role,
        expiresAt: link.expires_at.toISOString(),
        email: target?.email ?? null,
        name: target?.display_name ?? null,
        // Display name of whoever made an invite (null for a reset link); nothing else about why it was made.
        invitedBy: inviter,
        sees: invited?.sees ?? null,
        locations: invited?.locations ?? false,
      });
    }),

    /** Creates an account from an invite link and signs in (the server creates the library). */
    acceptInvite: createAuthEndpoint(
      '/invite/accept',
      {
        method: 'POST',
        body: z.object({
          token: tokenSchema,
          email: emailSchema,
          name: nameSchema,
          password: passwordSchema,
          acknowledgeOperatorAccess: z.boolean().default(false),
        }),
      },
      async (ctx) => {
        const { token, email, name, password } = ctx.body;
        if (!ctx.body.acknowledgeOperatorAccess) {
          throw apiError(
            'BAD_REQUEST',
            'ACKNOWLEDGEMENT_REQUIRED',
            'Confirm that you understand the server operator can access your photos.',
          );
        }
        enforcePolicy(password, email, name);
        const ip = clientIp(ctx.request?.headers ?? ctx.headers);
        const passwordHash = await hashPassword(password);
        let created: { userId: string };
        try {
          created = await withTransaction(pool, async (client) => {
            const { link } = await resolveLink(client, token, 'invite', { forUpdate: true });
            const taken = await client.query('SELECT 1 FROM users WHERE email = $1', [email.toLowerCase()]);
            if ((taken.rowCount ?? 0) > 0) throw errors.emailTaken();
            const user = await createUser(client, { email, name, role: link.role, libraryAccess: link.library_access, passwordHash });
            await client.query('UPDATE invites SET used_at = now(), used_by = $2 WHERE id = $1', [link.id, user.userId]);
            // Albums shared with this email before the account existed (server: album sharing).
            const sharesAttached = await attachPendingShares(client, { inviteId: link.id, userId: user.userId, email });
            await audit(client, 'invite.accept', {
              actorId: user.userId,
              target: user.userId,
              detail: { invite_id: link.id, role: link.role, library_access: link.library_access, ip, ...(sharesAttached > 0 ? { album_shares_attached: sharesAttached } : {}) },
            });
            return user;
          });
        } catch (error) {
          // The same email accepted concurrently through another invite.
          if (isUniqueViolation(error)) throw errors.emailTaken();
          throw error;
        }
        await startSession(ctx, created.userId);
        ctx.setStatus(201);
        return ctx.json(await me(created.userId));
      },
    ),

    /**
     * Sends a single-use reset link to the address, if it has an account. The answer is the same
     * either way, and so is the time it takes (src/forgot.ts).
     */
    forgotPassword: createAuthEndpoint('/forgot-password', { method: 'POST', body: z.object({ email: emailSchema }) }, async (ctx) => {
      if (!config.mail) throw apiError('CONFLICT', 'MAIL_OFF', 'This server sends no mail. Its owner can make a reset link.');
      const startedAt = performance.now();
      await askForLink(pool, { email: ctx.body.email, ip: clientIp(ctx.request?.headers ?? ctx.headers), secret: config.secret });
      await evenly(startedAt);
      if (config.workerSleeps) ctx.setHeader(WAKE_HEADER, '1');
      return ctx.json({ status: true });
    }),

    /**
     * Sets a new password with a reset link (the owner's, or one sent by mail). Ends all the user's
     * sessions, connected apps and other reset links.
     */
    resetPassword: createAuthEndpoint(
      '/link/reset-password',
      { method: 'POST', body: z.object({ token: tokenSchema, newPassword: passwordSchema }) },
      async (ctx) => {
        const ip = clientIp(ctx.request?.headers ?? ctx.headers);
        const userId = await withTransaction(pool, async (client) => {
          const { link, target } = await resolveLink(client, ctx.body.token, 'reset', { forUpdate: true });
          if (!target) throw errors.linkInvalid(); // resolveLink guarantees a live target for resets
          enforcePolicy(ctx.body.newPassword, target.email, target.display_name);
          await setCredentialPassword(client, target.id, await hashPassword(ctx.body.newPassword));
          await client.query('UPDATE invites SET used_at = now(), used_by = $2 WHERE id = $1', [link.id, target.id]);
          await deletePendingResets(client, target.id);
          const revoked = await client.query('DELETE FROM sessions WHERE user_id = $1', [target.id]);
          const apps = await endConnections(client, target.id);
          if (config.mail) await queueChangedMail(client, target.id);
          await audit(client, 'user.password_reset', {
            actorId: target.id,
            target: target.id,
            detail: { invite_id: link.id, sessions_revoked: revoked.rowCount ?? 0, apps_disconnected: apps, ip },
          });
          return target.id;
        });
        if (config.mail && config.workerSleeps) ctx.setHeader(WAKE_HEADER, '1');
        await startSession(ctx, userId);
        return ctx.json(await me(userId));
      },
    ),

    /**
     * Issues a single-use password reset link for another user (no email is sent). Replaces any
     * earlier unused reset link for that user. Their sessions stay valid until the link is used,
     * so issuing a link cannot be used to sign someone out.
     */
    createResetLink: createAuthEndpoint(
      '/admin/create-reset-link',
      { method: 'POST', use: [sessionMiddleware], body: z.object({ userId: z.uuid() }) },
      async (ctx) => {
        const session = ctx.context.session as SessionInfo;
        requireFresh(session);
        if (roleOf(session.user) !== 'owner') throw errors.forbidden();
        if (ctx.body.userId === session.user.id) throw errors.cannotChangeSelf();
        const { token, row } = await withTransaction(pool, async (client) => {
          const found = await client.query<{ role: Role; banned: boolean }>('SELECT role, banned FROM users WHERE id = $1 FOR UPDATE', [
            ctx.body.userId,
          ]);
          const target = found.rows[0];
          if (!target) throw errors.userNotFound();
          if (target.banned) throw apiError('CONFLICT', 'USER_DISABLED', 'Enable this user before resetting the password.');
          await deletePendingResets(client, ctx.body.userId);
          const created = await insertLink(client, {
            purpose: 'reset',
            role: target.role,
            createdBy: session.user.id,
            ttlSeconds: config.resetLinkTtlHours * 3600,
            userId: ctx.body.userId,
          });
          await audit(client, 'user.reset_link.create', {
            actorId: session.user.id,
            target: ctx.body.userId,
            detail: { invite_id: created.row.id, expires_at: created.row.expires_at.toISOString(), ip: clientIp(ctx.request?.headers ?? ctx.headers) },
          });
          return created;
        });
        ctx.setHeader('cache-control', 'no-store');
        ctx.setStatus(201);
        return ctx.json(linkCreated(row, token, config.publicUrl));
      },
    ),
  };

  const adminPaths = new Set(['/admin/list-users', '/admin/set-role', '/admin/ban-user', '/admin/unban-user']);

  const plugin = {
    id: 'openphotos',
    endpoints,
    rateLimit: [
      // Token-bearing and account-creating routes: 10 requests a minute per address.
      {
        pathMatcher: (path: string) => path === '/setup' || path.startsWith('/invite/accept') || path.startsWith('/link/'),
        window: 60,
        max: 10,
      },
      // Mails cost something, and a mailbox can be flooded: 10 an hour per address, whatever is typed in.
      { pathMatcher: (path: string) => path === '/forgot-password', window: FORGOT_SECONDS, max: REQUESTS_PER_ADDRESS },
    ],
    hooks: {
      before: [
        {
          // Owner and admin routes of the admin plugin need a fresh session (like every OpenPhotos
          // owner route), and owners cannot change or disable their own account.
          matcher: (ctx) => adminPaths.has(ctx.path ?? ''),
          handler: createAuthMiddleware(async (ctx) => {
            const session = await requireSession(ctx);
            requireFresh(session);
            if (ctx.path === '/admin/list-users') return;
            const body = (ctx.body ?? {}) as Record<string, unknown>;
            if (body.userId === session.user.id) throw errors.cannotChangeSelf();
            if (ctx.path === '/admin/set-role') {
              // One role per user (the users.role CHECK constraint); Better Auth would otherwise
              // accept a list and store "owner,admin".
              if (!isRole(body.role)) {
                throw apiError('BAD_REQUEST', 'INVALID_ROLE', 'The role must be owner, admin or member.');
              }
              const found = await pool.query<{ role: Role }>('SELECT role FROM users WHERE id = $1', [String(body.userId)]);
              if (found.rows[0]) previousRole.set(ctx.context, found.rows[0].role);
            }
          }),
        },
        {
          // The password policy applies to password changes too, and a change always signs out
          // the user's other sessions (as before).
          matcher: (ctx) => ctx.path === '/change-password',
          handler: createAuthMiddleware(async (ctx) => {
            const session = await requireSession(ctx);
            const body = (ctx.body ?? {}) as Record<string, unknown>;
            if (typeof body.newPassword === 'string') enforcePolicy(body.newPassword, session.user.email, session.user.name);
            return { context: { body: { ...body, revokeOtherSessions: true } } };
          }),
        },
        {
          // Users may change their display name, nothing else, through /update-user.
          matcher: (ctx) => ctx.path === '/update-user',
          handler: createAuthMiddleware(async (ctx) => {
            const body = (ctx.body ?? {}) as Record<string, unknown>;
            const keys = Object.keys(body);
            if (keys.some((key) => key !== 'name') || !nameSchema.safeParse(body.name).success) {
              throw apiError('BAD_REQUEST', 'INVALID_UPDATE', 'Only the display name can be changed here.');
            }
          }),
        },
      ],
      after: [
        {
          matcher: (ctx) => ctx.path === '/sign-in/email',
          handler: createAuthMiddleware(async (ctx) => {
            const ip = clientIp(ctx.request?.headers ?? ctx.headers);
            const returned = ctx.context.returned;
            if (isAPIError(returned)) {
              if (returned.statusCode !== 401 && returned.statusCode !== 403) return;
              const email = typeof ctx.body?.email === 'string' ? ctx.body.email.toLowerCase() : null;
              const found = email ? await pool.query<{ id: string }>('SELECT id FROM users WHERE email = $1', [email]) : null;
              const code = (returned.body as { code?: string } | undefined)?.code;
              await audit(pool, 'auth.login.failure', {
                target: found?.rows[0]?.id ?? null,
                detail: { reason: code === 'BANNED_USER' ? 'account_disabled' : 'invalid_credentials', ip },
              });
              return;
            }
            const userId = ctx.context.newSession?.user.id;
            if (userId) await audit(pool, 'auth.login.success', { actorId: userId, target: userId, detail: { ip, method: 'password' } });
          }),
        },
        {
          matcher: (ctx) => ctx.path === '/change-password',
          handler: createAuthMiddleware(async (ctx) => {
            const ip = clientIp(ctx.request?.headers ?? ctx.headers);
            const user = (ctx.context.newSession?.user ?? ctx.context.session?.user) as SessionUser | undefined;
            if (!user) return;
            const returned = ctx.context.returned;
            if (isAPIError(returned)) {
              const code = (returned.body as { code?: string } | undefined)?.code;
              if (code === 'INVALID_PASSWORD') {
                await audit(pool, 'user.password_change.failure', {
                  actorId: user.id,
                  target: user.id,
                  detail: { reason: 'invalid_current_password', ip },
                });
              }
              return;
            }
            await withTransaction(pool, async (client) => {
              // A link that was made for the old password must not undo the new one.
              await deletePendingResets(client, user.id);
              const apps = await endConnections(client, user.id);
              await audit(client, 'user.password_change', {
                actorId: user.id,
                target: user.id,
                detail: { other_sessions_revoked: true, apps_disconnected: apps, ip },
              });
            });
          }),
        },
        {
          matcher: (ctx) => ctx.path === '/revoke-sessions',
          handler: createAuthMiddleware(async (ctx) => {
            const user = ctx.context.session?.user as SessionUser | undefined;
            if (!user || isAPIError(ctx.context.returned)) return;
            await audit(pool, 'auth.logout_all', { actorId: user.id, target: user.id, detail: { ip: clientIp(ctx.request?.headers ?? ctx.headers) } });
          }),
        },
        {
          matcher: (ctx) => ctx.path === '/admin/set-role' || ctx.path === '/admin/ban-user' || ctx.path === '/admin/unban-user',
          handler: createAuthMiddleware(async (ctx) => {
            if (isAPIError(ctx.context.returned)) return;
            const actor = ctx.context.session?.user as SessionUser | undefined;
            const target = (ctx.context.returned as { user?: { id: string; role?: string } } | undefined)?.user;
            if (!actor || !target) return;
            const ip = clientIp(ctx.request?.headers ?? ctx.headers);
            if (ctx.path === '/admin/set-role') {
              const from = previousRole.get(ctx.context) ?? null;
              const to = isRole(target.role) ? target.role : null;
              if (!to || from === to) return;
              await withTransaction(pool, async (client) => {
                // A demotion voids the unused links the user may no longer create.
                if (from && RANK[to] < RANK[from]) await voidLinksBeyondRole(client, target.id, to);
                await audit(client, 'user.role_change', { actorId: actor.id, target: target.id, detail: { from_role: from, to_role: to, ip } });
              });
            } else if (ctx.path === '/admin/ban-user') {
              // Better Auth has already deleted the user's sessions; also void their pending links.
              await withTransaction(pool, async (client) => {
                await deletePendingResets(client, target.id);
                await voidLinksBeyondRole(client, target.id, 'disabled');
                const apps = await endConnections(client, target.id);
                await audit(client, 'user.disable', { actorId: actor.id, target: target.id, detail: { apps_disconnected: apps, ip } });
              });
            } else {
              await audit(pool, 'user.enable', { actorId: actor.id, target: target.id, detail: { ip } });
            }
          }),
        },
      ],
    },
  } satisfies BetterAuthPlugin;
  return plugin;
}
