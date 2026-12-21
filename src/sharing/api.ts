/**
 * Sharing an album by email (SHR-5): the owner's side of `server/README.md`, "Album sharing". Everyone needs an
 * account: a share with an email that has none creates an invite link that only lets that person sign up, and the
 * album appears for them once they do. There are no public links.
 *
 * The recipient's side (Shared with me, leaving an album) lives in the library store, next to the albums it lists.
 */
import { apiRequest, getJson, postJson } from '../api/http'

export type ShareRole = 'viewer' | 'contributor'

export type Share = {
  id: string
  /** Normalised by the server: trimmed and lower-case. */
  email: string
  /** The recipient's display name once the share is active; null while pending. */
  name: string | null
  userId: string | null
  role: ShareRole
  /** `active`: the person has an account and sees the album. `pending`: waiting for them to sign up. */
  status: 'active' | 'pending'
  createdAt: string
  acceptedAt: string | null
  /** Pending shares: when the invite link stops working; null once it was used, revoked or expired. */
  inviteExpiresAt: string | null
}

export type ShareResult = {
  /** `shared`: the email had an account and sees the album now. `invited`: a sign-up link was made. */
  status: 'shared' | 'invited'
  share: Share
  /** `invited` only: the single-use sign-up link. The server shows it this once; sharing again makes a new one. */
  inviteUrl: string | null
  inviteExpiresAt: string | null
  /** A notification mail was queued (SMTP configured). False: pass the link on yourself. */
  emailSent: boolean
}

export interface SharingApi {
  list(albumId: string): Promise<Share[]>
  /**
   * Shares the album, or (for an email that already has a share) updates its role. For a pending share this also
   * makes a fresh invite link and retires the old one, which is how "copy the link again" works.
   */
  share(albumId: string, email: string, role: ShareRole): Promise<ShareResult>
  setRole(albumId: string, shareId: string, role: ShareRole): Promise<Share>
  revoke(albumId: string, shareId: string): Promise<void>
}

const enc = encodeURIComponent

export const sharingApi: SharingApi = {
  list: (albumId) => getJson<Share[]>(`/api/albums/${enc(albumId)}/shares`),
  share: (albumId, email, role) => postJson<ShareResult>(`/api/albums/${enc(albumId)}/shares`, { email, role }),
  setRole: (albumId, shareId, role) =>
    apiRequest<Share>(`/api/albums/${enc(albumId)}/shares/${enc(shareId)}`, { method: 'PATCH', json: { role } }).then((r) => r.data),
  revoke: (albumId, shareId) =>
    apiRequest(`/api/albums/${enc(albumId)}/shares/${enc(shareId)}`, { method: 'DELETE' }).then(() => undefined),
}

/**
 * The email field's own check, before anything is sent: one `@`, something before it and a dotted domain after it,
 * no spaces. The server checks again (422) and normalises.
 */
export function isEmail(value: string): boolean {
  return /^[^\s@]{1,64}@[^\s@.]+(\.[^\s@.]+)+$/.test(value.trim()) && value.trim().length <= 320
}

/** Initials for an avatar: the first letters of the first and last word of a name, else of the email. */
export function initialsOf(name: string | null, email: string): string {
  const words = (name ?? '').trim().split(/\s+/).filter(Boolean)
  if (words.length > 0) {
    const first = [...words[0]!][0] ?? ''
    const last = words.length > 1 ? ([...words[words.length - 1]!][0] ?? '') : ''
    return (first + last).toLocaleUpperCase()
  }
  return ([...email][0] ?? '?').toLocaleUpperCase()
}

// --- Re-authentication -------------------------------------------------------------------------------------------

/**
 * Creating an invite needs a session younger than 12 hours (403 `reauth_required`). The client then sends the user
 * through sign-in and back to the album, where the dialog opens again and retries the share. What to retry is kept
 * in this tab's sessionStorage (never in the URL) and taken once.
 */
const PENDING_KEY = 'openphotos.pendingShare'

export type PendingShare = { albumId: string; email: string; role: ShareRole }

export function savePendingShare(pending: PendingShare) {
  try {
    sessionStorage.setItem(PENDING_KEY, JSON.stringify(pending))
  } catch {
    // Storage blocked: after signing in, the user shares again by hand.
  }
}

/** Returns and forgets the share to retry for this album, if there is one. */
export function takePendingShare(albumId: string): PendingShare | null {
  try {
    const raw = sessionStorage.getItem(PENDING_KEY)
    if (!raw) return null
    const pending = JSON.parse(raw) as Partial<PendingShare>
    if (pending.albumId !== albumId) return null
    sessionStorage.removeItem(PENDING_KEY)
    if (typeof pending.email !== 'string' || (pending.role !== 'viewer' && pending.role !== 'contributor')) return null
    return { albumId, email: pending.email, role: pending.role }
  } catch {
    return null
  }
}
