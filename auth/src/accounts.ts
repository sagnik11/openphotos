// Account rows the OpenPhotos endpoints write directly (setup and invite acceptance), and
// invite and reset links.
//
// Creating a user here rather than through Better Auth's adapter keeps the user, their
// credential account and the audit entry in one Postgres transaction. Libraries are not created
// here: the server (FastAPI) creates each user's library on their first request, together with
// its library key, because only the server holds the master key (OP-019).
//
// The rows match what Better Auth itself writes for an email-and-password user: a `users` row
// plus an `accounts` row with provider_id 'credential', account_id equal to the user id, and the
// password hash.
import type pg from 'pg';
import { uuidv7 } from './ids.ts';
import { hashToken, newToken, plausibleToken } from './tokens.ts';
import { errors } from './errors.ts';

export const ROLES = ['owner', 'admin', 'member'] as const;
export type Role = (typeof ROLES)[number];
export const isRole = (value: unknown): value is Role => typeof value === 'string' && (ROLES as readonly string[]).includes(value);
export const RANK: Record<Role, number> = { member: 0, admin: 1, owner: 2 };

export type Purpose = 'invite' | 'reset';

const UNIQUE_VIOLATION = '23505';

export function isUniqueViolation(error: unknown): boolean {
  return typeof error === 'object' && error !== null && (error as { code?: unknown }).code === UNIQUE_VIOLATION;
}

/**
 * What an account sees when the server has a shared library (server: openphotos.sharing.library):
 * `all`, everyone's photos, for an invite to the server; `albums`, only the albums shared with it, for
 * an invite that the server made for an album share. It is written when the invite is made and
 * copied from there; nothing in the request to accept one has a say in it.
 */
export type LibraryAccess = 'all' | 'albums';

export interface CreatedUser {
  userId: string;
}

export async function usersExist(db: Pick<pg.PoolClient, 'query'>): Promise<boolean> {
  const result = await db.query('SELECT 1 FROM users LIMIT 1');
  return (result.rowCount ?? 0) > 0;
}

export async function createUser(
  client: pg.PoolClient,
  { email, name, role, libraryAccess, passwordHash }: { email: string; name: string; role: Role; libraryAccess: LibraryAccess; passwordHash: string },
): Promise<CreatedUser> {
  const userId = uuidv7();
  await client.query(
    `INSERT INTO users (id, email, display_name, role, library_access, email_verified, created_at, updated_at)
     VALUES ($1, $2, $3, $4, $5, false, now(), now())`,
    [userId, email.toLowerCase(), name, role, libraryAccess],
  );
  // account_id (text) and user_id (uuid) get separate parameters: Postgres cannot give one
  // parameter two types.
  await client.query(
    `INSERT INTO accounts (id, account_id, provider_id, user_id, password, created_at, updated_at)
     VALUES ($1, $2, 'credential', $3, $4, now(), now())`,
    [uuidv7(), userId, userId, passwordHash],
  );
  return { userId };
}

export async function setCredentialPassword(client: pg.PoolClient, userId: string, passwordHash: string): Promise<void> {
  const updated = await client.query(
    `UPDATE accounts SET password = $2, updated_at = now() WHERE user_id = $1 AND provider_id = 'credential'`,
    [userId, passwordHash],
  );
  if ((updated.rowCount ?? 0) === 0) {
    await client.query(
      `INSERT INTO accounts (id, account_id, provider_id, user_id, password, created_at, updated_at)
       VALUES ($1, $2, 'credential', $3, $4, now(), now())`,
      [uuidv7(), userId, userId, passwordHash],
    );
  }
}

export interface LinkRow {
  id: string;
  purpose: Purpose;
  role: Role;
  library_access: LibraryAccess;
  created_by: string;
  user_id: string | null;
  created_at: Date;
  expires_at: Date;
  used_at: Date | null;
}

export interface LinkTarget {
  id: string;
  email: string;
  display_name: string;
  banned: boolean;
}

/**
 * The token goes in the fragment, so it never reaches server or proxy logs or `Referer`.
 */
export function linkUrl(publicUrl: string, purpose: Purpose, token: string): string {
  return `${publicUrl}/${purpose === 'invite' ? 'invite' : 'reset'}#${token}`;
}

export async function insertLink(
  db: Pick<pg.PoolClient, 'query'>,
  {
    purpose,
    role,
    libraryAccess = 'albums',
    createdBy,
    ttlSeconds,
    userId = null,
  }: { purpose: Purpose; role: Role; libraryAccess?: LibraryAccess; createdBy: string; ttlSeconds: number; userId?: string | null },
): Promise<{ token: string; row: LinkRow }> {
  const token = newToken();
  const result = await db.query<LinkRow>(
    `INSERT INTO invites (id, token_hash, created_by, role, purpose, user_id, library_access, created_at, expires_at)
     VALUES ($1, $2, $3, $4, $5, $6, $7, now(), now() + make_interval(secs => $8))
     RETURNING id, purpose, role, library_access, created_by, user_id, created_at, expires_at, used_at`,
    [uuidv7(), hashToken(token), createdBy, role, purpose, userId, libraryAccess, ttlSeconds],
  );
  return { token, row: result.rows[0]! };
}

/**
 * Finds a usable link or throws. With `forUpdate` the row stays locked until the transaction
 * ends, so a link cannot be used twice concurrently.
 */
export async function resolveLink(
  db: Pick<pg.PoolClient, 'query'>,
  token: string,
  purpose: Purpose | null,
  { forUpdate = false }: { forUpdate?: boolean } = {},
): Promise<{ link: LinkRow; target: LinkTarget | null; inviter: string | null }> {
  if (!plausibleToken(token)) throw errors.linkInvalid();
  const found = await db.query<LinkRow>(
    `SELECT id, purpose, role, library_access, created_by, user_id, created_at, expires_at, used_at
     FROM invites WHERE token_hash = $1 ${forUpdate ? 'FOR UPDATE' : ''}`,
    [hashToken(token)],
  );
  const link = found.rows[0];
  let target: LinkTarget | null = null;
  if (link?.user_id) {
    const users = await db.query<LinkTarget>('SELECT id, email, display_name, banned FROM users WHERE id = $1', [link.user_id]);
    target = users.rows[0] ?? null;
  }
  if (!link || (purpose !== null && link.purpose !== purpose) || (link.purpose === 'reset' && (!target || target.banned))) {
    throw errors.linkInvalid();
  }
  if (link.used_at !== null) throw errors.linkUsed();
  if (link.expires_at.getTime() <= Date.now()) throw errors.linkExpired();
  // Who made an invite, by display name only (an invite for a reset names its target instead).
  let inviter: string | null = null;
  if (link.purpose === 'invite') {
    const made = await db.query<{ display_name: string }>('SELECT display_name FROM users WHERE id = $1', [link.created_by]);
    inviter = made.rows[0]?.display_name ?? null;
  }
  return { link, target, inviter };
}

/**
 * What the page of an invite says before the account is made. `everyone`: they will see everyone's
 * photos and the others theirs. `shared`: only what is shared with them, since the invite came with
 * an album; that there is more on this server is not said. `own`: neither.
 */
export async function invitedTo(
  db: Pick<pg.PoolClient, 'query'>,
  link: Pick<LinkRow, 'id' | 'role' | 'library_access'>,
): Promise<{ sees: 'everyone' | 'shared' | 'own'; locations: boolean }> {
  if (link.role === 'member' && link.library_access !== 'all') {
    const album = await db.query('SELECT 1 FROM album_shares WHERE invite_id = $1 LIMIT 1', [link.id]);
    return { sees: (album.rowCount ?? 0) > 0 ? 'shared' : 'own', locations: false };
  }
  const found = await db.query<{ key: string }>(
    `SELECT key FROM settings WHERE key IN ('library.shared', 'library.shared_locations') AND value = 'true'::jsonb`,
  );
  const on = new Set(found.rows.map((row) => row.key));
  const shared = on.has('library.shared');
  return { sees: shared ? 'everyone' : 'own', locations: shared && on.has('library.shared_locations') };
}

/** Unused links a user created stop working when they lose the right to create them. */
export async function voidLinksBeyondRole(db: Pick<pg.PoolClient, 'query'>, userId: string, role: Role | 'disabled'): Promise<number> {
  if (role === 'owner') return 0;
  const result =
    role === 'admin'
      ? await db.query(
          `DELETE FROM invites WHERE created_by = $1 AND used_at IS NULL AND (purpose = 'reset' OR role <> 'member')`,
          [userId],
        )
      : await db.query('DELETE FROM invites WHERE created_by = $1 AND used_at IS NULL', [userId]);
  return result.rowCount ?? 0;
}

/**
 * Album sharing (SHR-5): when an invite that the server created for a pending album share is
 * accepted, every pending share for the new user's email becomes theirs, in the transaction
 * that creates the user. The other unused invites made for those shares are deleted: they were
 * created for this email, which now has an account.
 *
 * Only an invite made for a pending share *with the same email* attaches anything. Emails are
 * not verified, so signing up through some other invite (even one made for another person's
 * share) with an address that has pending shares does not claim them; the sharer shares again
 * instead (the server then attaches to the existing account).
 * Returns how many shares were attached.
 */
export async function attachPendingShares(
  client: Pick<pg.PoolClient, 'query'>,
  { inviteId, userId, email }: { inviteId: string; userId: string; email: string },
): Promise<number> {
  const normalised = email.trim().toLowerCase();
  // The invite used must have been made for a share with this very email. Otherwise anyone holding
  // some share invite could sign up with another person's email and claim their pending shares.
  const linked = await client.query('SELECT 1 FROM album_shares WHERE invite_id = $1 AND email = $2 AND user_id IS NULL LIMIT 1', [
    inviteId,
    normalised,
  ]);
  if ((linked.rowCount ?? 0) === 0) return 0;
  const others = await client.query<{ invite_id: string }>(
    `SELECT DISTINCT invite_id FROM album_shares
     WHERE email = $1 AND user_id IS NULL AND invite_id IS NOT NULL AND invite_id <> $2`,
    [normalised, inviteId],
  );
  const attached = await client.query(
    `UPDATE album_shares SET user_id = $1, accepted_at = now(), updated_at = now(), invite_id = NULL
     WHERE email = $2 AND user_id IS NULL`,
    [userId, normalised],
  );
  const stale = others.rows.map((row) => row.invite_id);
  if (stale.length > 0) await client.query('DELETE FROM invites WHERE id = ANY($1::uuid[]) AND used_at IS NULL', [stale]);
  return attached.rowCount ?? 0;
}

export async function deletePendingResets(db: Pick<pg.PoolClient, 'query'>, userId: string): Promise<void> {
  await db.query(`DELETE FROM invites WHERE user_id = $1 AND purpose = 'reset' AND used_at IS NULL`, [userId]);
}

