// Audit log entries for security-relevant events (03-architecture.md section 7), written to the
// server's `audit_log` table.
//
// Details carry ids, roles, reasons and the client address, never passwords, tokens, hashes, an
// email typed at sign-in (people sometimes type a password into the email field) or cookies. A
// guard refuses detail keys that look like those.
import type { Queryable } from './db.ts';
import { uuidv7 } from './ids.ts';

const FORBIDDEN_KEYS = ['password', 'token', 'hash', 'secret', 'email', 'cookie', 'credential', 'publickey'];

export type AuditAction =
  | 'setup.complete'
  | 'setup.failure'
  | 'auth.login.success'
  | 'auth.login.failure'
  | 'auth.logout_all'
  | 'invite.create'
  | 'invite.revoke'
  | 'invite.accept'
  | 'user.role_change'
  | 'user.disable'
  | 'user.enable'
  | 'user.password_change'
  | 'user.password_change.failure'
  | 'user.reset_link.create'
  | 'user.password_reset'
  | 'user.forgot_password' // written by the statement in src/forgot.ts
  | 'passkey.add'
  | 'passkey.rename'
  | 'passkey.remove'
  | 'agent.connect';

export interface AuditEntry {
  actorId?: string | null;
  target?: string | null;
  detail?: Record<string, unknown>;
}

export function checkDetail(detail: Record<string, unknown>): void {
  for (const key of Object.keys(detail)) {
    const lowered = key.toLowerCase();
    if (FORBIDDEN_KEYS.some((word) => lowered.includes(word))) {
      throw new Error(`audit detail must not contain ${JSON.stringify(key)}`);
    }
  }
}

export async function audit(db: Queryable, action: AuditAction, { actorId = null, target = null, detail }: AuditEntry = {}): Promise<void> {
  const cleaned = detail ? Object.fromEntries(Object.entries(detail).filter(([, v]) => v !== undefined)) : undefined;
  if (cleaned) checkDetail(cleaned);
  await db.query('INSERT INTO audit_log (id, actor_id, action, target, detail) VALUES ($1, $2, $3, $4, $5)', [
    uuidv7(),
    actorId,
    action,
    target,
    cleaned && Object.keys(cleaned).length > 0 ? JSON.stringify(cleaned) : null,
  ]);
}
