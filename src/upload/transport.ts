/**
 * What the upload engine needs from the network, and the error it understands.
 * The engine imports only this file, never `api.ts`, so tests can drive it with a fake.
 */

/** A request that failed. `kind` tells a dropped connection from an answer with a status. */
export class TransportError extends Error {
  readonly kind: 'network' | 'http'
  readonly status: number
  /** The server's machine-readable code (`detail.code`), when it sent one. */
  readonly code: string | undefined
  /** Milliseconds the server asked us to wait (`Retry-After`). */
  readonly retryAfterMs: number | undefined
  /** The rest of `detail` (`maxBytes`, `missingParts`, `failure`, ...). */
  readonly detail: Record<string, unknown>

  constructor(
    kind: 'network' | 'http',
    init: { status?: number; code?: string; message?: string; retryAfterMs?: number; detail?: Record<string, unknown> } = {},
  ) {
    super(init.message ?? (kind === 'network' ? 'network error' : `HTTP ${init.status ?? 0}`))
    this.name = 'TransportError'
    this.kind = kind
    this.status = init.status ?? 0
    this.code = init.code
    this.retryAfterMs = init.retryAfterMs
    this.detail = init.detail ?? {}
  }
}

export type ServerUploadState = 'uploading' | 'verifying' | 'complete' | 'failed' | 'aborted' | 'expired'

/** A resumable session, as the server describes it. */
export type SessionInfo = {
  id: string
  state: ServerUploadState
  /** Bytes per part; the last part may be shorter. Always use the session's value. */
  partSize: number
  /** Parts the server holds, 1-based. */
  receivedParts: number[]
  expiresAt: string | null
  assetId: string | null
  duplicate: boolean
  failure: string | null
}

export type CreateRequest = {
  fileName: string
  size: number
  mime: string
  sha256?: string
  lastModified?: number
  relativePath?: string
}

/** `restored`: the duplicate was in the Trash until now. */
export type CreateResult = { duplicate: true; assetId: string; restored?: boolean } | { duplicate: false; session: SessionInfo }

export type CompleteResult =
  | { state: 'complete'; assetId: string; duplicate: boolean; restored?: boolean }
  | { state: 'verifying' }

/** Largest file worth trying to send in one request: the size of a part (server/README.md, "Uploads"). */
export const WHOLE_MAX_BYTES = 8 * 1024 * 1024
export const NEEDS_SESSION = 'too_large_for_one_request'

export type RequestOptions = { signal: AbortSignal }

export interface UploadTransport {
  create(request: CreateRequest, options: RequestOptions): Promise<CreateResult>
  /** Sends one part. `onProgress` reports the bytes of this part that have left the browser. */
  putPart(
    id: string,
    part: number,
    body: Blob,
    options: RequestOptions & { onProgress: (loaded: number) => void },
  ): Promise<{ size: number }>
  /**
   * Sends a small file as a whole, in one request without a session. Left out: always use sessions. Throws a
   * `TransportError` with the code `NEEDS_SESSION` when this file, or this server, needs one.
   */
  sendWhole?(
    request: CreateRequest,
    body: Blob,
    options: RequestOptions & { onProgress: (loaded: number) => void },
  ): Promise<{ assetId: string; duplicate: boolean; restored?: boolean }>
  status(id: string, options: RequestOptions): Promise<SessionInfo>
  complete(id: string, options: RequestOptions): Promise<CompleteResult>
  /** Which of these SHA-256 hashes (hex) the library already has: hash -> asset id. One request, up to 1000 hashes. */
  check(hashes: string[], options: RequestOptions): Promise<Record<string, string>>
  /** The user's open sessions, for resuming after a reload. */
  list(options: RequestOptions): Promise<SessionInfo[]>
  /** Removes the session on the server. Idempotent. */
  abort(id: string): Promise<void>
}

export class AbortedError extends Error {
  constructor() {
    super('aborted')
    this.name = 'AbortError'
  }
}
