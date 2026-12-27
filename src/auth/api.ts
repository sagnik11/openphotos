/**
 * Typed calls to the OpenPhotos routes that are not part of Better Auth's own client: the auth service's plugin
 * (setup, invites, reset links; auth/README.md "Routes") and FastAPI (`/api/me`, keys, storage; server/README.md).
 * All go through `apiRequest`, so they send the CSRF header and report errors as `ApiError`.
 */
import { apiRequest, getJson, postJson } from '../api/http'

export type Role = 'owner' | 'admin' | 'member'
export const ROLES: readonly Role[] = ['owner', 'admin', 'member']

export type Me = { id: string; email: string; displayName: string; role: Role; libraryId: string; createdAt: string }

export const fetchMe = () => apiRequest<Me>('/api/me', { emit: false }).then((r) => r.data)

// --- Auth service plugin -------------------------------------------------------------------------------------

/** `mail`: the server sends mail, so a forgotten password can be reset by it. */
export type SetupStatus = { needsSetup: boolean; setupTokenRequired: boolean; mail?: boolean }
export const fetchSetupStatus = () => getJson<SetupStatus>('/api/auth/setup/status', { emit: false })

/** Lets the session live another `OPENPHOTOS_SESSION_IDLE_DAYS`, up to its absolute end (auth/README.md). */
export const extendSession = () => postJson('/api/auth/get-session', undefined, { emit: false })

export const setupOwner = (body: { setupToken?: string; email: string; name: string; password: string }) =>
  postJson<{ user: unknown }>('/api/auth/setup', body, { emit: false })

export type LinkInfo = { purpose: 'invite' | 'reset'; role: Role; expiresAt: string; email: string | null; name: string | null; invitedBy?: string | null; /** Of an invite: whose photos the new account sees. */ sees?: 'everyone' | 'shared' | 'own' | null; locations?: boolean }
export const inspectLink = (token: string) => postJson<LinkInfo>('/api/auth/link/inspect', { token }, { emit: false })

export const acceptInvite = (body: { token: string; email: string; name: string; password: string; acknowledgeOperatorAccess: boolean }) =>
  postJson<{ user: unknown }>('/api/auth/invite/accept', body, { emit: false })

/** Asks for a reset link by mail. The answer is the same whether or not the address has an account. */
export const askForReset = (email: string) => postJson<{ status: boolean }>('/api/auth/forgot-password', { email }, { emit: false })

export const resetPassword = (body: { token: string; newPassword: string }) =>
  postJson<{ user: unknown }>('/api/auth/link/reset-password', body, { emit: false })

/** Whether any album is shared with the signed-in user (a new account from a share invite); false on any error. */
export const hasSharedAlbums = () =>
  getJson<unknown[]>('/api/shared-albums', { emit: false }).then(
    (albums) => Array.isArray(albums) && albums.length > 0,
    () => false,
  )

export type CreatedLink = { id: string; purpose: 'invite' | 'reset'; role: Role; token: string; link: string; expiresAt: string }
export const createInvite = (role: Role) => postJson<CreatedLink>('/api/auth/invite/create', { role })
export const createResetLink = (userId: string) => postJson<CreatedLink>('/api/auth/admin/create-reset-link', { userId })

export type PendingLink = { id: string; purpose: 'invite' | 'reset'; role: Role; userId: string | null; createdAt: string; expiresAt: string }
export const listInvites = () => getJson<PendingLink[]>('/api/auth/invite/list')
export const revokeInvite = (id: string) => postJson<{ status: boolean }>('/api/auth/invite/revoke', { id })

// --- FastAPI: mail (owner only) ------------------------------------------------------------------------------

export type MailStatus = { configured: boolean; host: string | null; port: number | null; sender: string | null; testTo: string }
export type MailReason =
  | 'host_not_found'
  | 'unreachable'
  | 'encryption_failed'
  | 'not_supported'
  | 'login_refused'
  | 'sender_refused'
  | 'recipient_refused'
  | 'try_later'
  | 'rejected'
  | 'failed'
export type MailTest = { id: string; status: 'waiting' | 'sending' | 'sent' | 'failed'; reason: MailReason | null; code: number | null }
export const fetchMailStatus = () => getJson<MailStatus>('/api/admin/mail')
export const sendTestMail = () => postJson<MailTest>('/api/admin/mail/test')
export const fetchMailTest = (id: string) => getJson<MailTest>(`/api/admin/mail/test/${id}`)

// --- FastAPI: keys (owner only) ------------------------------------------------------------------------------

export type KeyChallenge = { purpose: 'setup' | 'rotation' | 'reminder'; groups: number[] }
/** `environment`: external key mode (OPENPHOTOS_MASTER_KEY, e.g. a Cloudflare secret made with `openphotos keys init`). */
export type KeySource = 'file' | 'environment'
export type KeyStatus = {
  status: string
  message: string
  masterKeyId?: string | null
  keyFile: string | null
  keySource?: KeySource | null
  kitConfirmedAt: string | null
  kitReminderDue?: boolean
  challenge: KeyChallenge | null
  /** A change of the master key: `prepared` waits for the new kit, `committed` for its end. */
  rotation?: 'prepared' | 'committed' | null
  /** Only in external key mode. */
  externalKeys?: { api: ProcessKeys; worker: ProcessKeys | null } | null
  previousKeyFilePresent?: boolean
  bucketKeys?: BucketKeys | null
  backup?: BackupHealth | null
}
/** The ids of the keys a process was started with (OPENPHOTOS_MASTER_KEY and OPENPHOTOS_MASTER_KEY_NEXT). */
export type ProcessKeys = { keyId: string | null; nextKeyId: string | null; nextProblem: string | null; seenAt: string | null }
/** The encrypted database backups in the bucket: daily, and after larger changes. */
export type BackupHealth = {
  state: 'ok' | 'failing' | 'overdue' | 'none'
  lastSuccessAt: string | null
  problem: string | null
  detail: string | null
  failedAt: string | null
  /** Photos and videos of everyone added since the last good backup; null when there is none yet. */
  photosSince?: number | null
}
/** Whether the bucket holds a copy of every encryption key (needed to read photos if the database is lost). */
export type BucketKeys = {
  state: 'ok' | 'missing' | 'error' | 'overdue' | 'unchecked'
  missing: number
  checkedAt: string | null
  problem: string | null
}
/** The setup answer. In external key mode `kit` and `keyFile` are null: the owner already holds the kit. */
export type Kit = {
  kit: string | null
  masterKeyId: string
  instanceId: string
  keyFile: string | null
  external?: boolean
  challenge: KeyChallenge
  warning: string
}
/** A kit the server just made and showed once (not an external key). */
export type ShownKit = Kit & { kit: string }

/** What the start needs of it: answered from the server's memory, where the full status takes many database reads. */
export type KeyState = Pick<KeyStatus, 'status' | 'keyFile' | 'keySource' | 'masterKeyId'>
export const fetchKeyState = () => getJson<KeyState>('/api/admin/keys/state', { emit: false })
export const fetchKeyStatus = () => getJson<KeyStatus>('/api/admin/keys')
export const setupKeys = () => postJson<Kit>('/api/admin/keys/setup')
export const fetchKitChallenge = () => postJson<KeyChallenge>('/api/admin/keys/challenge')
export const confirmKit = (groups: [string, string]) => postJson<KeyStatus>('/api/admin/keys/confirm', { groups })

/** Starts a change of the master key. With a key file the answer has the new kit, once. */
export const prepareRotation = () => postJson<Kit>('/api/admin/keys/rotation')
export const confirmRotation = (groups: [string, string]) => postJson<KeyStatus>('/api/admin/keys/rotation/confirm', { groups })
export const abandonRotation = () => apiRequest('/api/admin/keys/rotation', { method: 'DELETE' }).then(() => {})
/** Deletes everything only the old kit opens. */
export const finishRotation = () => postJson<KeyStatus>('/api/admin/keys/rotation/finish')
export const deletePreviousKey = () => postJson<KeyStatus>('/api/admin/keys/rotation/cleanup')

/** After an older copy of the database was restored: what a repair of its keys would read. */
export type KeyRepairInfo = { databaseKeyId: string | null; provider: Provider; bucket: string; endpoint: string | null; needsCredentials: boolean }
export const fetchKeyRepair = () => getJson<KeyRepairInfo>('/api/admin/keys/repair', { emit: false })
export const repairKeys = (credentials?: StorageCredentials) =>
  postJson<{ status: string }>('/api/admin/keys/repair', credentials ? { credentials } : {}, { emit: false })

// --- FastAPI: storage (owner only) ---------------------------------------------------------------------------

export type Provider = 's3' | 'gcs'
export type StorageCredentials = { accessKeyId?: string; secretAccessKey?: string; serviceAccountJson?: string }
export type StorageSettings = {
  provider: Provider
  bucket: string
  prefix: string
  region?: string | null
  endpoint?: string | null
  pathStyle: boolean
  credentials?: StorageCredentials
  keepCredentials?: boolean
}

export type StepStatus = 'ok' | 'info' | 'warn' | 'fail' | 'unknown' | 'skipped'
export type CheckStep = { id: string; title: string; status: StepStatus; message: string; remediation?: string | null }
export type CheckReport = {
  provider: string
  bucket: string
  checkedAt: string
  canSave: boolean
  overall: 'ok' | 'warn' | 'unknown' | 'fail'
  counts: Record<string, number>
  results: CheckStep[]
}

/** Originals in the bucket that the database does not know (from the server's last weekly look). They are never deleted. */
/** The run that makes originals the database does not know photos again: the one going on, or the last one. */
export type BringBack = {
  /** `stopped`: it failed too often; started again, it goes on where it was. */
  state: 'running' | 'stopped' | 'done'
  startedAt: string
  finishedAt: string | null
  found: number
  foundBytes: number
  handled: number
  handledBytes: number
  added: number
  /** These stay in the bucket as they are. */
  duplicate: number
  damaged: number
  unknownLibrary: number
  unknownKey: number
  unknownType: number
}

/** The database looks like an older copy, so the server does not empty the trash by itself. */
export type TrashHold = {
  since: string
  /** About when that copy was made; null when unknown. */
  setBackTo: string | null
  /** Files in anyone's trash whose time is over. */
  waiting: number
  retentionDays: number
  /** What it was seen by; sent back with the owner's answer. */
  signs: string[]
}

export type HeldFiles = {
  checkedAt: string
  count: number
  bytes: number
  firstAt: string | null
  lastAt: string | null
  /** The bucket has backups the database has not recorded: it looks like an older copy, from about `setBackTo`. */
  setBack: boolean
  setBackTo: string | null
  /** The newest backup from before that: later ones do not know the missing photos either. */
  backupId: string | null
  backupAt: string | null
}

export type StorageConfig = {
  configured: boolean
  source: 'database' | 'environment' | 'none'
  provider: string | null
  bucket: string | null
  prefix: string
  region: string | null
  endpoint: string | null
  pathStyle: boolean
  credentials: { stored: boolean; kind: string | null; hint: string | null }
  locked: boolean
  lastCheckAt: string | null
  report: CheckReport | null
  heldFiles?: HeldFiles | null
  bringBack?: BringBack | null
  trashHold?: TrashHold | null
}

export const fetchStorage = () => getJson<StorageConfig>('/api/admin/storage')
/** Where the server runs (null unless on Cloudflare), and how long its database and bucket take to answer, in milliseconds. */
export type ServerDistance = {
  location: string | null
  region: string | null
  country: string | null
  databaseMs: number
  bucketMs: number | null
}
export const fetchDistance = () => getJson<ServerDistance>('/api/admin/storage/distance')
export const testStorage = (settings: StorageSettings) => postJson<CheckReport>('/api/admin/storage/test', settings)
export const saveStorage = (settings: StorageSettings) =>
  apiRequest<StorageConfig>('/api/admin/storage', { method: 'PUT', json: settings }).then((r) => r.data)
export const recheckStorage = () => postJson<CheckReport>('/api/admin/storage/recheck')
export const startBringBack = () => postJson<BringBack>('/api/admin/storage/bring-back').then(() => {})
export const confirmTrash = (signs: string[]) => postJson<void>('/api/admin/storage/trash-confirm', { signs }).then(() => {})

/** Members cannot read key status; any upload route answers 409 `setup_incomplete` until the owner finishes setup. */
export const probeKeysReady = () => apiRequest('/api/uploads', { emit: false }).then(() => true)
