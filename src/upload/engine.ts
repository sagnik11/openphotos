/**
 * The upload engine (OP-024). Framework-free: it knows files, a transport, a hasher and a queue store, and
 * publishes immutable snapshots for a UI to render. See docs in README ("Uploading") and the PR for the design.
 *
 *  - A queue of files. How many are sent at once follows the connection (`adaptive`, see adaptive.ts): the limit
 *    counts the files being sent as well as the part requests in flight. Without `adaptive` the numbers are fixed:
 *    `maxFiles`, `partsPerFile`, `maxParts`. Large files (`largeBytes`) never take all the places, so photos do not
 *    wait behind videos.
 *  - A small file (up to one part) goes to the server as a whole, in one request without a session. The files that
 *    wait behind it are hashed meanwhile and looked for in the library together, so that their turn is spent sending.
 *  - Per larger file: hash (worker) -> create session (a known hash ends here as a duplicate) -> send missing parts
 *    -> complete (poll while the server verifies).
 *  - A large file is sent at once, without its hash: reading all of it takes minutes. The hash is made meanwhile,
 *    slowly and for one file at a time, only to find out whether the library has the file already; then the
 *    sending stops.
 *  - Failures: network errors, 5xx and 429 retry with exponential backoff and jitter (Retry-After wins), for hours
 *    if nothing gets through at all; a file that fails while others get through is given up after a few tries;
 *    409/410/404 on a session start a new session; 413/415 are final; offline waits for the `online` event.
 *  - A session that ended (401) fails nothing either: everything waits for `setSignedIn(true)` (see keep.ts).
 *  - No bucket to store files in (`setStorage`, or a 503 that says so): nothing is sent and nothing fails. Every
 *    file waits until the bucket is there; the app tells the engine when it is.
 *  - Resume: every file is saved in a QueueStore as it is added, later with its session id and a content
 *    fingerprint. After a reload the file is gone, so the item is `interrupted` until the user selects it again; `add` recognises it, checks the
 *    fingerprint, asks the server which parts it has and sends only the others.
 */
import { start as startControl, tick, troubled, type Control } from './adaptive'
import type { Adaptive } from './connection'
import { Gate, type Room } from './gate'
import { AbortedError, NEEDS_SESSION, TransportError, WHOLE_MAX_BYTES, type CreateRequest, type SessionInfo, type UploadTransport } from './transport'
import { SUBTLE_MAX_BYTES } from './hashCore'
import type { HashResult, Hasher } from './hasher'
import type { QueueRecord, QueueStore } from './queueStore'

export type UploadState =
  | 'queued'
  | 'hashing'
  | 'uploading'
  | 'finishing'
  | 'paused'
  | 'done'
  | 'duplicate'
  | 'failed'
  | 'interrupted'

export type UploadErrorCode =
  | 'network'
  /** Nothing behind the edge answered (an empty 502, 503 or 504): most likely the server is starting. */
  | 'starting'
  | 'server'
  /** The bucket did not take the request this time, or did not answer. */
  | 'bucket'
  /** The bucket refused the request for good: somebody has to look at it before a retry helps. */
  | 'bucket-refused'
  /** The server cannot use its encryption keys. */
  | 'keys'
  | 'auth'
  | 'setup'
  | 'too-large'
  | 'unsupported'
  | 'changed'
  | 'expired'
  /** The browser cannot read the file (any more): moved, changed, on a device or in the cloud. */
  | 'unreadable'
  | 'rejected'
  | 'unknown'

export type UploadError = {
  code: UploadErrorCode
  /** The server's own words, when it sent any. */
  message?: string
  status?: number
  /** From a 413: the largest file the server takes. */
  maxBytes?: number
  /** Whether the Retry button can help. */
  retryable: boolean
}

/** Why no file can be stored: no bucket is connected, or the saved one cannot be opened with the server's keys. */
export type StorageProblem = 'not_connected' | 'unreadable'

/**
 * What a file waits for: the network, a bucket to go to, the server to answer (`server`: it is probably starting),
 * a new sign-in, the next try of a request that failed, or the file itself (`file`: reading its first bytes takes long, most likely
 * because it is being fetched from the cloud or a slow device).
 */
export type Waiting = 'network' | 'storage' | 'signin' | 'server' | 'retry' | 'file'

export type UploadItemView = {
  id: string
  name: string
  relativePath: string | null
  size: number
  type: string
  state: UploadState
  bytesDone: number
  /** 0 to 100, whole numbers; 100 only when the file is finished. */
  percent: number
  /** Bytes per second over the last few seconds. */
  speed: number
  etaSeconds: number | null
  error: UploadError | null
  assetId: string | null
  /** A duplicate that was in the Trash and is back in the library. */
  restored?: boolean
  /** Files chosen together have the same number (see `nextBatch`). Null: added by an import, not chosen. */
  batch?: number | null
  /** The album the file goes into once it is uploaded (or found to be a duplicate), if any. */
  albumId: string | null
  waiting: Waiting | null
  partsDone: number
  partsTotal: number
  /** The file itself, for a thumbnail. Null for an interrupted upload (nothing to read until re-selected). */
  file: File | null
}

export type UploadSummary = {
  /** Every item the list shows. */
  total: number
  queued: number
  /** hashing, uploading or finishing */
  active: number
  paused: number
  done: number
  duplicate: number
  /** Of the duplicates, those that came back from the Trash. */
  restored?: number
  failed: number
  interrupted: number
  /** Anything still moving or waiting its turn: queued, hashing, uploading, finishing. */
  busy: boolean
  /** Over the files that are not failed or interrupted. */
  bytesTotal: number
  bytesDone: number
  percent: number
  speed: number
  etaSeconds: number | null
  offline: boolean
  /** Set while nothing can be stored; the files that are not finished wait. */
  storage: StorageProblem | null
}

export type UploadSnapshot = { items: UploadItemView[]; summary: UploadSummary }

export type UploadOptions = {
  /** Follow the connection. The app does; null (the default) uses the fixed numbers below. */
  adaptive: Adaptive | null
  /** Waiting files that are hashed and looked for in the library before their turn. The app does; default 0. */
  ahead: number
  /** Bytes of files read into memory at once to hash them. Default 64 MiB. */
  hashBytes: number
  /** Files uploading at once. Default 3. */
  maxFiles: number
  /** Parts in flight per file. Default 2. */
  partsPerFile: number
  /** Part requests in flight across all files. Default `maxFiles * partsPerFile`. */
  maxParts: number
  /** Files over this size are large: sent before they are hashed, and limited to `maxLargeFiles`. */
  largeBytes: number
  /** Large files uploading at once. Default `maxFiles - 1`, at least 1. */
  maxLargeFiles: number
  retry: {
    /** Failures in a row before the file fails, counting those while other requests with files get through. Default 7. */
    attempts: number
    /** Waiting between tries before the file fails even if nothing gets through. Default 12 hours. */
    lastingMs: number
    /** The same when the server answers with an error of its own (500). Default 15 minutes. */
    errorMs: number
    baseMs: number
    maxMs: number
  }
  /** New sessions allowed for one file after the server cancels or loses one. Default 3. */
  maxRestarts: number
  /** Hashes found within this window go to the server in one `POST /uploads/check`. */
  checkBatchMs: number
  /** How often to ask a session that is `verifying`. */
  pollMs: number
  /** Minimum gap between notifications for progress-only changes. */
  progressThrottleMs: number
}

export type UploadInput =
  | File
  | {
      file: File
      relativePath?: string | null
      /** Asks the browser for the file again: it may have been empty only because it was still being copied. */
      reread?: () => Promise<File | null>
      /** The browser listed it but would not hand it over; `file` has the name and nothing else. */
      unreadable?: boolean
    }

/** A file that finished: uploaded (`done`) or already in the library (`duplicate`, with that asset's id). */
export type FinishedUpload = { id: string; assetId: string; albumId: string | null; state: 'done' | 'duplicate' }

export type EngineDeps = {
  transport: UploadTransport
  hasher: Hasher
  store: QueueStore
  options?: Partial<Omit<UploadOptions, 'retry'>> & { retry?: Partial<UploadOptions['retry']> }
  now?: () => number
  random?: () => number
  makeId?: () => string
  /** Starting network state. Defaults to `navigator.onLine`. */
  online?: boolean
}

// ---------------------------------------------------------------------------------------------------------------

export const DEFAULT_OPTIONS: UploadOptions = {
  adaptive: null,
  ahead: 0,
  hashBytes: SUBTLE_MAX_BYTES,
  maxFiles: 3,
  partsPerFile: 2,
  maxParts: 6,
  largeBytes: SUBTLE_MAX_BYTES,
  maxLargeFiles: 2,
  retry: { attempts: 7, lastingMs: 12 * 3600_000, errorMs: 15 * 60_000, baseMs: 1000, maxMs: 30_000 },
  maxRestarts: 3,
  checkBatchMs: 50,
  pollMs: 2000,
  progressThrottleMs: 150,
}

/** With `adaptive`: parts of one file in flight. More would make the server wait for the ones before them. */
const LANES = 4
/** With `adaptive`: how many places a file counts for at most, so that one with many parts does not go alone. */
const WANTS = 2
/** What a part is taken to be until the server has said so. */
const USUAL_PART = 8 * 1024 * 1024
const MAX_HASHING = 4
const EARLY_MS = 500
/** A small file is sent as a whole this many times without an answer before it goes through a session. */
const MAX_UNANSWERED = 2
/** After this many files in a row that needed one for that reason, the next ones do not try. */
const MAX_WHOLE_FAILED = 3
/** On a bad connection single requests break off often: so many times more tries than for other failures. */
const NETWORK_TRIES = 3
/** Every so many questions about a file the server verifies, ask it to go on, in case the check has stopped. */
const NUDGE_EVERY = 30
/** A failure asks for less only if something got through this recently. Before that, the server is simply not there. */
const ALIVE_MS = 30_000
const SPEED_WINDOW_MS = 5000
const SPEED_STALL_MS = 3000
const MAX_RETRY_AFTER_MS = 5 * 60_000
const MAX_MISSING_ROUNDS = 3
/** Reading the ends of a file takes a moment. After this long, say that the file is what we wait for. */
const SLOW_READ_MS = 10_000
/** A saved file the server never heard of is kept this long, as long as a session. */
const KEEP_UNSENT_MS = 7 * 24 * 3600_000

/** Bytes per second over a sliding window; zero when no data arrived for a few seconds. */
export class SpeedMeter {
  private samples: Array<{ t: number; b: number }> = []

  record(t: number, bytes: number) {
    const last = this.samples[this.samples.length - 1]
    if (last && t - last.t < 100) last.b = bytes
    else this.samples.push({ t, b: bytes })
    const cutoff = t - SPEED_WINDOW_MS
    while (this.samples.length > 2 && this.samples[0].t < cutoff) this.samples.shift()
  }

  rate(now: number): number {
    const samples = this.samples.filter((s) => s.t >= now - SPEED_WINDOW_MS)
    if (samples.length < 2) return 0
    const first = samples[0]
    const last = samples[samples.length - 1]
    if (now - last.t > SPEED_STALL_MS || last.t <= first.t) return 0
    return Math.max(0, ((last.b - first.b) / (last.t - first.t)) * 1000)
  }

  reset() {
    this.samples = []
  }
}

/** Total bytes of the given 1-based parts of a file split into `partSize` pieces. */
export function bytesOfParts(size: number, partSize: number, parts: Iterable<number>): number {
  const count = Math.ceil(size / partSize)
  let total = 0
  for (const p of parts) {
    if (p >= 1 && p <= count) total += Math.min(partSize, size - (p - 1) * partSize)
  }
  return total
}

function sleep(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) return reject(new AbortedError())
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', onAbort)
      resolve()
    }, ms)
    const onAbort = () => {
      clearTimeout(timer)
      reject(new AbortedError())
    }
    signal.addEventListener('abort', onAbort, { once: true })
  })
}

/** Waits for `work`, but no longer than until `signal` says stop. `work` goes on. */
function untilAborted(work: Promise<void>, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const onAbort = () => reject(new AbortedError())
    if (signal.aborted) return onAbort()
    signal.addEventListener('abort', onAbort, { once: true })
    void work.then(resolve, reject).finally(() => signal.removeEventListener('abort', onAbort))
  })
}

/** The browser's answers when a file it was given cannot be read. */
const isUnreadable = (e: unknown) =>
  e instanceof DOMException && ['NotReadableError', 'NotFoundError', 'SecurityError', 'InvalidStateError'].includes(e.name)

const UNREADABLE: UploadError = { code: 'unreadable', retryable: true }

const isAbort = (e: unknown) => e instanceof AbortedError || (e instanceof DOMException && e.name === 'AbortError')

// Signals thrown inside a pass to steer the loop in `process`.
class RestartSignal extends Error {
  readonly resetHash: boolean
  readonly error: UploadError
  constructor(resetHash: boolean, error: UploadError) {
    super('restart')
    this.resetHash = resetHash
    this.error = error
  }
}
class FatalError extends Error {
  readonly error: UploadError
  constructor(error: UploadError) {
    super(error.message ?? error.code)
    this.error = error
  }
}
class MissingParts extends Error {
  readonly parts: number[]
  constructor(parts: number[]) {
    super('parts missing')
    this.parts = parts
  }
}
class AlreadyComplete extends Error {}
class NeedsSession extends Error {
  /** The server said so. Otherwise it is a guess, from requests that got no answer. */
  readonly said: boolean
  constructor(said: boolean) {
    super('needs a session')
    this.said = said
  }
}

type Verdict =
  /** `patient`: it will pass by itself, however long it takes, and does not use up the tries. */
  | { action: 'retry'; error: UploadError; patient?: boolean }
  | { action: 'wait-storage'; problem: StorageProblem }
  | { action: 'wait-signin' }
  | { action: 'restart'; resetHash: boolean; error: UploadError }
  | { action: 'fatal'; error: UploadError }
  | { action: 'missing'; parts: number[] }
  | { action: 'complete' }

/**
 * Codes of `KeyLifecycleError` (server/src/openphotos/keys) and of a server that refuses to run without its key.
 * `key_copy_unavailable` is none: the bucket did not take the copy of a key, and the server tries again after 5 s.
 */
const KEY_PROBLEM = /^(?!key_copy_unavailable$)(master_key|keys?|envelope)_/

/** Decides what a failed request means for the file. Exported for tests. */
export function classify(e: TransportError): Verdict {
  const { status, code } = e
  const message = e.kind === 'http' ? e.message : undefined
  const base = { message, status: status || undefined }
  if (e.kind === 'network') return { action: 'retry', error: { code: 'network', retryable: true } }
  if (status === 503 && code === 'storage_not_configured') return { action: 'wait-storage', problem: 'not_connected' }
  if (status === 503 && code === 'credentials_unreadable') return { action: 'wait-storage', problem: 'unreadable' }
  if (status === 503 && (code === 'storage_unavailable' || code === 'key_copy_unavailable')) return { action: 'retry', error: { code: 'bucket', ...base, retryable: true } }
  if ((status === 503 || status === 409) && code === 'asset_being_deleted') {
    // The same file was deleted for good a moment ago. What was sent stays; only the last step has to wait.
    return { action: 'retry', patient: true, error: { code: 'server', ...base, retryable: true } }
  }
  if (status === 503 && code === 'previous_part_missing') {
    // The part before this one is still on its way. If that one fails for good, so does the file.
    return { action: 'retry', patient: true, error: { code: 'server', ...base, retryable: true } }
  }
  if (code !== undefined && KEY_PROBLEM.test(code)) {
    // The keys are checked soon after a start; anything else needs the owner.
    return { action: code === 'keys_not_checked' ? 'retry' : 'fatal', error: { code: 'keys', ...base, retryable: true } }
  }
  if (code === undefined && (status === 502 || status === 503 || status === 504)) {
    return { action: 'retry', error: { code: 'starting', ...base, retryable: true } }
  }
  if (status === 408 || status === 425 || status === 429 || status >= 500 || (status === 400 && code === 'part_incomplete')) {
    return { action: 'retry', error: { code: 'server', ...base, retryable: true } }
  }
  if (status === 401) return { action: 'wait-signin' }
  if (status === 403) return { action: 'fatal', error: { code: 'auth', ...base, retryable: true } }
  if (status === 404 || status === 410) {
    return { action: 'restart', resetHash: false, error: { code: 'expired', ...base, retryable: true } }
  }
  if (status === 409) {
    switch (code) {
      case 'part_mismatch':
      case 'hash_mismatch':
        return { action: 'restart', resetHash: true, error: { code: 'changed', ...base, retryable: true } }
      case 'upload_failed': {
        const failure = e.detail.failure
        const changed = failure === 'part_mismatch' || failure === 'hash_mismatch'
        return { action: 'restart', resetHash: changed, error: { code: 'changed', ...base, retryable: true } }
      }
      case 'upload_not_active':
        return { action: 'restart', resetHash: false, error: { code: 'expired', ...base, retryable: true } }
      case 'upload_complete':
        return { action: 'complete' }
      case 'parts_missing': {
        const parts = Array.isArray(e.detail.missingParts) ? e.detail.missingParts.filter((p) => typeof p === 'number') : []
        return { action: 'missing', parts }
      }
      case 'bucket_refused':
        return { action: 'fatal', error: { code: 'bucket-refused', ...base, retryable: true } }
      case 'setup_incomplete':
        return { action: 'fatal', error: { code: 'setup', ...base, retryable: true } }
      default:
        return { action: 'fatal', error: { code: 'rejected', ...base, retryable: false } }
    }
  }
  if (status === 413) {
    const maxBytes = typeof e.detail.maxBytes === 'number' ? e.detail.maxBytes : undefined
    return { action: 'fatal', error: { code: 'too-large', ...base, maxBytes, retryable: false } }
  }
  if (status === 415) return { action: 'fatal', error: { code: 'unsupported', ...base, retryable: false } }
  return { action: 'fatal', error: { code: 'rejected', ...base, retryable: false } }
}

/** Files being sent, and the parts they want in flight. */
type Load = Record<'small' | 'large', { files: number; parts: number }>

/** Of `limit` part requests, how many large files leave to photos while there are any. */
const keptForSmall = (limit: number) => (limit > 4 ? 2 : 1)

type Item = {
  id: string
  name: string
  size: number
  type: string
  lastModified: number
  relativePath: string | null
  file: File | null
  state: UploadState
  error: UploadError | null
  assetId: string | null
  restored: boolean
  batch: number | null
  albumId: string | null
  sessionId: string | null
  partSize: number
  expiresAt: number | null
  received: Set<number>
  confirmed: number
  inflight: Map<number, number>
  sha256: string | null
  fingerprint: string | null
  /** The file was re-selected after a reload: check its fingerprint against the saved one before resuming. */
  needsVerify: boolean
  restarts: number
  waiting: Waiting | null
  ctl: AbortController | null
  running: boolean
  cancelled: boolean
  /** Hashes the file and looks for it in the library before its turn (small files). Never fails. */
  ahead: Promise<void> | null
  /** The library was asked, and does not have the file. */
  checked: boolean
  /** Requests with the whole file that got no answer. Any of them may have arrived. */
  unanswered: number
  /** Looks for a copy in the library while the file is being sent (large files). */
  search: AbortController | null
  meter: SpeedMeter
  createdAt: number
  view: UploadItemView | null
}

const FINISHED: UploadState[] = ['done', 'duplicate']

export class UploadEngine {
  readonly options: UploadOptions
  private readonly transport: UploadTransport
  private readonly hasher: Hasher
  private readonly store: QueueStore
  private readonly now: () => number
  private readonly random: () => number
  private readonly makeId: () => string

  private readonly items = new Map<string, Item>()
  /** Every part request goes through `parts`, every hash that a file waits for through `hashing`. */
  private readonly parts: Gate
  private readonly hashing: Gate
  private control: Control | null
  /** Since the last look at the connection: when that was, bytes sent, and how long answers took. */
  private lastLook = 0
  private sent = 0
  private answers: number[] = []
  /** When a request last succeeded. */
  private aliveAt = -Infinity
  private readonly listeners = new Set<() => void>()
  private readonly finishListeners = new Set<(finished: FinishedUpload) => void>()
  /** Files for an album that finished while nobody listened: the app shell was gone because the session had ended. */
  private unheard: FinishedUpload[] = []
  /** Files held back by `online`, `signedIn` or `storage`, to look again when one changes. */
  private readonly waiters = new Set<() => void>()
  private online: boolean
  private signedIn = true
  private storage: StorageProblem | null = null
  /** Requests with bytes of files, and completions, that succeeded. */
  private through = 0
  /** The searches for copies run one after another. */
  private searches: Promise<void> = Promise.resolve()
  private checkQueue: Array<{ sha: string; resolve: (assetId: string | null | undefined) => void }> = []
  private checkTimer: ReturnType<typeof setTimeout> | null = null
  /** Whether the server takes files in one request, until it says that it does not. */
  private whole = true
  private wholeFailed = 0

  private batches = 0
  private version = 0
  private cachedVersion = -1
  private cached: UploadSnapshot = { items: [], summary: emptySummary() }
  private lastNotify = 0
  private notifyTimer: ReturnType<typeof setTimeout> | null = null
  private ticker: ReturnType<typeof setInterval> | null = null

  constructor(deps: EngineDeps) {
    const o = deps.options ?? {}
    const maxFiles = Math.max(1, o.maxFiles ?? DEFAULT_OPTIONS.maxFiles)
    const partsPerFile = Math.max(1, o.partsPerFile ?? DEFAULT_OPTIONS.partsPerFile)
    this.options = {
      ...DEFAULT_OPTIONS,
      ...o,
      maxFiles,
      partsPerFile,
      maxParts: Math.max(1, o.maxParts ?? maxFiles * partsPerFile),
      maxLargeFiles: Math.max(1, o.maxLargeFiles ?? maxFiles - 1),
      retry: { ...DEFAULT_OPTIONS.retry, ...o.retry },
    }
    this.transport = deps.transport
    this.hasher = deps.hasher
    this.store = deps.store
    this.now = deps.now ?? Date.now
    this.random = deps.random ?? Math.random
    this.makeId = deps.makeId ?? randomId
    this.parts = new Gate(() => this.room())
    this.hashing = new Gate(() => ({ count: MAX_HASHING, bytes: this.hashBytes(), large: 0, smallFirst: 0 }))
    this.control = this.options.adaptive && startControl(this.options.adaptive.range())
    this.online = deps.online ?? (typeof navigator === 'undefined' ? true : navigator.onLine)
  }

  // --- subscription -----------------------------------------------------------------------------------------

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener)
    return () => this.listeners.delete(listener)
  }

  /** Called once per file as it finishes (uploaded or a duplicate), with the album it was meant for. */
  onFinished(listener: (finished: FinishedUpload) => void): () => void {
    this.finishListeners.add(listener)
    for (const finished of this.unheard.splice(0)) listener(finished)
    return () => this.finishListeners.delete(listener)
  }

  /** The same object until something changes, so it works with `useSyncExternalStore`. */
  getSnapshot = (): UploadSnapshot => {
    if (this.cachedVersion !== this.version) {
      this.cached = this.buildSnapshot()
      this.cachedVersion = this.version
    }
    return this.cached
  }

  /** Listens for the browser going offline and online. Returns the function that stops listening. */
  attach(target: Pick<Window, 'addEventListener' | 'removeEventListener'> = window): () => void {
    const on = () => this.setOnline(true)
    const off = () => this.setOnline(false)
    target.addEventListener('online', on)
    target.addEventListener('offline', off)
    if (typeof navigator !== 'undefined') this.setOnline(navigator.onLine)
    return () => {
      target.removeEventListener('online', on)
      target.removeEventListener('offline', off)
    }
  }

  setOnline(online: boolean) {
    if (this.online === online) return
    this.online = online
    this.bump(true)
    if (online) for (const wake of [...this.waiters]) wake()
  }

  /** False: the session ended. Nothing is sent and nothing fails; `true` lets the files go on where they were. */
  setSignedIn(signedIn: boolean) {
    if (this.signedIn === signedIn) return
    this.signedIn = signedIn
    this.bump(true)
    if (!signedIn) return
    for (const wake of [...this.waiters]) wake()
    this.pump()
  }

  /** Whether there are files that are not in the library yet and could still be sent. */
  hasWork(): boolean {
    for (const item of this.items.values()) if (item.file && !FINISHED.includes(item.state)) return true
    return false
  }

  /** Stops everything and forgets the files. What the server has of them stays there, to be resumed. */
  dispose() {
    const items = [...this.items.values()]
    this.items.clear()
    for (const item of items) {
      item.cancelled = true
      item.ctl?.abort()
      this.stopSearch(item)
    }
    this.bump(true)
  }

  /** Says whether files have a bucket to go to. While they do not, they wait; `null` lets them go on. */
  setStorage(problem: StorageProblem | null) {
    if (this.storage === problem) return
    this.storage = problem
    for (const item of this.items.values()) item.view = null
    this.bump(true)
    if (problem !== null) return
    for (const wake of [...this.waiters]) wake()
    this.pump()
  }

  // --- commands ---------------------------------------------------------------------------------------------

  /** A number for files that are chosen together, for `add`. */
  nextBatch(): number {
    return ++this.batches
  }

  /** Loads uploads that were interrupted by a reload. They wait, without a file, until it is selected again. */
  async restore(): Promise<void> {
    const records = await this.store.list()
    const now = this.now()
    // The server knows which sessions are still open; a record for any other one is stale. If the
    // server cannot be asked, keep the records: resuming will find out.
    let open: Map<string, SessionInfo> | null = null
    try {
      open = new Map((await this.transport.list({ signal: new AbortController().signal })).map((s) => [s.id, s]))
    } catch {
      open = null
    }
    for (const r of records) {
      if (this.items.has(r.id)) continue
      if (open && r.sessionId !== null && !open.has(r.sessionId)) {
        void this.store.remove(r.id)
        continue
      }
      const until = r.sessionId === null ? r.createdAt + KEEP_UNSENT_MS : r.expiresAt
      if (until !== null && until < now) {
        void this.store.remove(r.id)
        continue
      }
      const item = this.newItem({
        id: r.id,
        name: r.name,
        size: r.size,
        type: r.type,
        lastModified: r.lastModified,
        relativePath: r.relativePath,
        file: null,
      })
      item.state = 'interrupted'
      item.albumId = r.albumId ?? null
      item.sessionId = r.sessionId
      item.partSize = r.partSize
      item.fingerprint = r.fingerprint
      item.expiresAt = r.expiresAt
      item.createdAt = r.createdAt
      const session = r.sessionId === null ? undefined : open?.get(r.sessionId)
      if (session) {
        // Show what is there already. The server is asked again when the file is selected.
        item.partSize = session.partSize
        item.received = new Set(session.receivedParts)
        item.confirmed = bytesOfParts(item.size, item.partSize, item.received)
      }
    }
    this.bump(true)
  }

  /**
   * Queues files. A file that matches an interrupted upload (same name, size and modified time) takes that
   * upload's place and resumes it, once its content fingerprint agrees. An upload that has a session also takes a
   * file with the same name and size but another time: the photo picker of iPhones hands out a new copy at every
   * pick, dated then, and the fingerprint still tells whether it is the same file. Returns how many were new and
   * resumed, and the item id of every input, in the same order.
   * With `albumId`, each file is added to that album when it finishes (see `onFinished`); the album is kept
   * with the queue record, so an upload resumed after a reload still goes there.
   */
  add(inputs: UploadInput[], options: { albumId?: string | null; batch?: number } = {}): { added: number; resumed: number; ids: string[] } {
    const albumId = options.albumId ?? null
    const ids: string[] = []
    let added = 0
    let resumed = 0
    const interrupted = new Map<string, Item[]>()
    /** By name and size alone: only uploads whose content can be checked before anything more is sent. */
    const redated = new Map<string, Item[]>()
    const keyOf = (f: Pick<File, 'name' | 'size' | 'lastModified'>) => `${f.size}/${f.lastModified}/${f.name}`
    const looseKeyOf = (f: Pick<File, 'name' | 'size'>) => `${f.size}/${f.name}`
    const note = (map: Map<string, Item[]>, key: string, item: Item) => {
      const same = map.get(key)
      if (same) same.push(item)
      else map.set(key, [item])
    }
    for (const item of this.items.values()) {
      if (item.state !== 'interrupted') continue
      note(interrupted, keyOf(item), item)
      if (item.sessionId !== null && item.fingerprint !== null) note(redated, looseKeyOf(item), item)
    }
    // An upload is in both maps: one already taken by an earlier file is passed over.
    const take = (list: Item[] | undefined) => {
      let item = list?.shift()
      while (item && item.state !== 'interrupted') item = list!.shift()
      return item
    }
    const fresh: Item[] = []
    for (const input of inputs) {
      const file = input instanceof File ? input : input.file
      const relativePath = input instanceof File ? null : (input.relativePath ?? null)
      const match = take(interrupted.get(keyOf(file))) ?? take(redated.get(looseKeyOf(file)))
      if (match) {
        match.file = file
        match.lastModified = file.lastModified
        match.type = file.type || match.type
        match.needsVerify = match.sessionId !== null
        if (albumId) match.albumId = albumId
        match.state = 'queued'
        match.batch = options.batch ?? null
        match.view = null
        ids.push(match.id)
        resumed++
        continue
      }
      const item = this.newItem({
        id: this.makeId(),
        name: file.name,
        size: file.size,
        type: file.type,
        lastModified: file.lastModified,
        relativePath,
        file,
      })
      item.albumId = albumId
      item.batch = options.batch ?? null
      item.state = 'queued'
      fresh.push(item)
      ids.push(item.id)
      added++
    }
    // Saved before anything is sent, so that a reload cannot lose a file without a trace.
    void this.store.put(...fresh.map((item) => this.record(item)))
    this.bump(true)
    this.pump()
    return { added, resumed, ids }
  }

  pause(id: string) {
    const item = this.items.get(id)
    if (!item || !['queued', 'hashing', 'uploading', 'finishing'].includes(item.state)) return
    item.state = 'paused'
    item.waiting = null
    item.inflight.clear()
    item.meter.reset()
    item.ctl?.abort()
    this.stopSearch(item)
    this.bump(true, item)
  }

  resume(id: string) {
    const item = this.items.get(id)
    if (!item || item.state !== 'paused') return
    item.state = 'queued'
    this.bump(true, item)
    this.pump()
  }

  /** Stops the file at once (the request in flight is aborted), removes it and deletes its session on the server. */
  cancel(id: string) {
    const item = this.items.get(id)
    if (!item) return
    item.cancelled = true
    item.ctl?.abort()
    this.stopSearch(item)
    this.items.delete(id)
    void this.store.remove(id)
    if (item.sessionId && !FINISHED.includes(item.state)) void this.transport.abort(item.sessionId).catch(() => {})
    this.bump(true)
    this.pump()
  }

  retry(id: string) {
    const item = this.items.get(id)
    if (!item || item.state !== 'failed' || !item.file) return
    item.error = null
    item.restarts = 0
    item.state = 'queued'
    this.bump(true, item)
    this.pump()
  }

  pauseAll() {
    for (const id of [...this.items.keys()]) this.pause(id)
  }

  resumeAll() {
    for (const id of [...this.items.keys()]) this.resume(id)
  }

  /** Cancels every upload that has not finished. */
  cancelAll() {
    for (const item of [...this.items.values()]) if (!FINISHED.includes(item.state)) this.cancel(item.id)
  }

  /** Removes finished uploads (done and duplicates) from the list. */
  clearFinished() {
    for (const item of [...this.items.values()]) if (FINISHED.includes(item.state)) this.items.delete(item.id)
    this.bump(true)
  }

  // --- scheduling -------------------------------------------------------------------------------------------

  private pump() {
    if (this.storage !== null || !this.signedIn) return this.updateTicker()
    const load = this.load()
    for (const item of this.items.values()) {
      if (item.state !== 'queued' || item.running || !item.file) continue
      if (!this.hasPlace(item, load)) {
        if (!this.isLarge(item)) break // nor has any other
        continue
      }
      this.count(load, item)
      void this.run(item)
    }
    this.lookAhead()
    this.updateTicker()
  }

  /**
   * The next files are read and looked for in the library while others are being sent. A known one ends there and
   * never takes a place; a new one can be sent the moment its turn comes.
   */
  private lookAhead() {
    if (this.holdingBack() !== null) return
    let ahead = 0
    for (const item of this.items.values()) {
      if (item.state !== 'queued' || item.running || !item.file || item.sessionId || this.isLarge(item)) continue
      if (++ahead > this.options.ahead) return
      if (item.ahead || item.checked) continue
      item.ahead = this.prepare(item).finally(() => {
        item.ahead = null
        if (FINISHED.includes(item.state)) this.pump()
      })
    }
  }

  private async prepare(item: Item) {
    const open = () => !item.cancelled && !item.sessionId && item.sha256 !== null
    try {
      if (item.fingerprint === null) {
        const { sha256, fingerprint } = await this.hashed(item, new AbortController().signal, true)
        item.sha256 = sha256
        item.fingerprint = fingerprint
      }
      if (!open()) return
      const known = await this.checkKnown(item.sha256!)
      if (known === undefined || !open()) return
      if (known !== null) this.finish(item, 'duplicate', known)
      else item.checked = true
    } catch {
      // It could not be read: its turn finds that out as well, and says so.
    }
  }

  /** The files being sent. One the server is checking (`finishing`) sends nothing, so it does not take a place. */
  private load(): Load {
    const load: Load = { small: { files: 0, parts: 0 }, large: { files: 0, parts: 0 } }
    for (const item of this.items.values()) if (item.running && item.state !== 'finishing') this.count(load, item)
    return load
  }

  private count(load: Load, item: Item) {
    const kind = this.isLarge(item) ? load.large : load.small
    const parts = Math.ceil(item.size / (item.partSize || USUAL_PART)) - item.received.size
    kind.files++
    kind.parts += Math.max(1, Math.min(WANTS, parts))
  }

  private hasPlace(item: Item, { small, large }: Load): boolean {
    const files = small.files + large.files
    if (this.control === null) {
      return files < this.options.maxFiles && (!this.isLarge(item) || large.files < this.options.maxLargeFiles)
    }
    const { limit } = this.control
    if (this.isLarge(item)) {
      return files < limit && large.files < Math.max(1, Math.floor(limit / 2)) && small.parts + large.parts < limit
    }
    // One photo is always on its way, however many videos there are.
    if (small.files === 0) return true
    return files < limit && small.parts + Math.min(large.parts, limit - keptForSmall(limit)) < limit
  }

  /** What the part requests share. */
  private room(): Room {
    if (this.control === null) {
      const count = this.options.maxParts
      return { count, bytes: Infinity, large: count, smallFirst: 0 }
    }
    const { limit } = this.control
    const kept = this.sendingSmall() ? keptForSmall(limit) : 0
    return { count: limit, bytes: this.options.adaptive!.bytes, large: Math.max(1, limit - kept), smallFirst: kept }
  }

  private sendingSmall(): boolean {
    for (const item of this.items.values()) {
      if (item.running && item.state === 'uploading' && !this.isLarge(item)) return true
    }
    return false
  }

  private hashBytes(): number {
    return Math.min(this.options.hashBytes, this.options.adaptive?.bytes ?? Infinity)
  }

  /** Once a second while files are being sent: what happened since the last look decides how many go on. */
  private look() {
    const now = this.now()
    const { control } = this
    if (control && this.options.adaptive) {
      const range = this.options.adaptive.range()
      const { small, large } = this.load()
      const full =
        small.files + large.files >= control.limit || this.parts.used + this.parts.waiting >= control.limit
      const busy = full && this.holdingBack() === null
      const seen = { ms: now - this.lastLook, bytes: this.sent, busy, answersMs: this.answers }
      this.steer(control.limit > range.max ? startControl(range) : tick(control, seen, range))
    }
    this.lastLook = now
    this.sent = 0
    this.answers = []
  }

  private steer(next: Control) {
    const more = this.control !== null && next.limit > this.control.limit
    this.control = next
    if (!more) return
    this.parts.wake()
    this.pump()
  }

  /** A request failed. If that says "too much at once", send less. */
  private notice(e: TransportError) {
    if (!this.control || !this.online) return
    const tooMuch = e.kind === 'network' || e.status === 408 || e.status === 429 || e.status >= 500
    if (!tooMuch || e.code === 'asset_being_deleted' || (e.code !== undefined && KEY_PROBLEM.test(e.code))) return
    if (e.status !== 429 && this.now() - this.aliveAt > ALIVE_MS) return
    this.steer(troubled(this.control, this.options.adaptive!.range()))
  }

  private isLarge(item: Item) {
    return item.size > this.options.largeBytes
  }

  private async run(item: Item) {
    item.running = true
    const ctl = new AbortController()
    item.ctl = ctl
    item.state = item.sessionId && !item.needsVerify ? 'uploading' : 'hashing'
    this.bump(true, item)
    try {
      await this.process(item, ctl.signal)
    } catch (e) {
      if (item.cancelled || ctl.signal.aborted || isAbort(e)) return
      if (e instanceof FatalError) this.fail(item, e.error)
      else this.fail(item, { code: 'unknown', message: e instanceof Error ? e.message : undefined, retryable: true })
    } finally {
      item.ctl = null
      item.running = false
      this.pump()
    }
  }

  /** Runs sessions for one file until it finishes: a restart signal starts the next one. */
  private async process(item: Item, signal: AbortSignal) {
    for (;;) {
      try {
        await this.pass(item, signal)
        return
      } catch (e) {
        if (!(e instanceof RestartSignal)) throw e
        item.restarts++
        if (item.restarts > this.options.maxRestarts) throw new FatalError(e.error)
        this.dropSession(item, e.resetHash, false)
      }
    }
  }

  /** One session: create or look up, send what is missing, complete. */
  private async pass(item: Item, signal: AbortSignal) {
    if (item.sessionId && item.needsVerify) {
      this.setState(item, 'hashing')
      const { fingerprint } = await this.read(item, signal, false)
      item.needsVerify = false
      // A different file with the same name, size and date: its old session is not ours to continue.
      if (fingerprint !== item.fingerprint) this.dropSession(item, true, true)
    }

    let verifying = false
    if (!item.sessionId) {
      if (item.ahead) {
        await untilAborted(item.ahead, signal)
        if (FINISHED.includes(item.state)) return
      }
      if (item.fingerprint === null) {
        this.setState(item, 'hashing')
        const hashed = await this.read(item, signal, !this.isLarge(item))
        item.sha256 = hashed.sha256
        item.fingerprint = hashed.fingerprint
        this.persist(item)
      }
      this.setState(item, 'uploading')
      // Ask first: a known file costs no session at all, and is not sent.
      if (item.sha256 && !item.checked) {
        const known = await this.checkKnown(item.sha256)
        if (signal.aborted) throw new AbortedError()
        if (known) return this.finish(item, 'duplicate', known)
      }
      if (this.whole && item.sha256 && item.size <= WHOLE_MAX_BYTES && this.transport.sendWhole) {
        if (await this.sendWhole(item, signal)) return
      }
      const created = await this.call(item, signal, () =>
        this.transport.create(createRequest(item), { signal }),
      )
      if (created.duplicate) return this.finish(item, this.copyOrSame(item, true), created.assetId, created.restored)
      this.adopt(item, created.session)
    } else {
      this.setState(item, 'uploading')
      const session = await this.call(item, signal, () => this.transport.status(item.sessionId!, { signal }))
      const next = this.afterStatus(item, session)
      if (next === 'finished') return
      verifying = next === 'verifying'
      this.adopt(item, session)
    }
    this.persist(item)

    if (verifying) return this.poll(item, signal)
    this.startSearch(item, signal)

    for (let round = 0; ; round++) {
      await this.sendMissing(item, signal)
      try {
        const result = await this.call(item, signal, () => this.transport.complete(item.sessionId!, { signal }))
        if (result.state === 'complete') {
          this.through++
          return this.finish(item, result.duplicate ? 'duplicate' : 'done', result.assetId, result.restored)
        }
        return this.poll(item, signal)
      } catch (e) {
        if (e instanceof MissingParts) {
          if (round >= MAX_MISSING_ROUNDS) throw new FatalError({ code: 'server', retryable: true })
          for (const p of e.parts) item.received.delete(p)
          item.confirmed = bytesOfParts(item.size, item.partSize, item.received)
          continue
        }
        if (e instanceof AlreadyComplete) {
          const session = await this.call(item, signal, () => this.transport.status(item.sessionId!, { signal }))
          if (this.afterStatus(item, session) === 'finished') return
        }
        throw e
      }
    }
  }

  /** Reads what identifies the file: its two ends, and all of it for the hash. */
  private async read(item: Item, signal: AbortSignal, wantSha: boolean): Promise<HashResult> {
    const slow = setTimeout(() => {
      if (signal.aborted) return
      item.waiting = 'file'
      this.bump(true, item)
    }, SLOW_READ_MS)
    try {
      return await this.hashed(item, signal, wantSha)
    } catch (e) {
      if (isUnreadable(e)) throw new FatalError(UNREADABLE)
      throw e
    } finally {
      clearTimeout(slow)
      if (item.waiting === 'file') item.waiting = null
    }
  }

  /** Hashing reads the file into memory: only so many bytes at once, however many files are being sent. */
  private async hashed(item: Item, signal: AbortSignal, wantSha: boolean): Promise<HashResult> {
    const ask = wantSha ? { size: item.size, large: false } : null
    if (ask) await this.hashing.acquire(ask, signal)
    try {
      return await this.hasher.hash(item.file!, { signal, wantSha })
    } finally {
      if (ask) this.hashing.release(ask)
    }
  }

  /**
   * A large file is on its way without its hash. Makes the hash in the background and asks whether the library has
   * the file; if so the sending stops there. Finding nothing, or not being able to ask, changes nothing: the server
   * compares the hash itself at the end.
   */
  private startSearch(item: Item, signal: AbortSignal) {
    if (signal.aborted || !this.isLarge(item) || item.sha256 !== null || item.search) return
    const ctl = new AbortController()
    item.search = ctl
    this.searches = this.searches.then(async () => {
      try {
        if (!ctl.signal.aborted) await this.search(item, ctl.signal)
      } catch {
        // Stopped, or the file could not be read: sending it finds that out as well.
      } finally {
        if (item.search === ctl) item.search = null
      }
    })
  }

  private stopSearch(item: Item) {
    item.search?.abort()
    item.search = null
  }

  private async search(item: Item, signal: AbortSignal) {
    const { sha256 } = await this.hasher.hash(item.file!, { signal, wantSha: true, background: true })
    if (sha256 === null || signal.aborted) return
    item.sha256 = sha256
    let copy = (await this.checkKnown(sha256)) ?? null
    if (copy === null && !signal.aborted) {
      // The check does not name a file in the Trash. Creating an upload with the hash does, and takes the file out
      // of there. If there is no such file, the upload this creates is not needed.
      const probe = await this.transport.create(createRequest(item), { signal: new AbortController().signal })
      if (probe.duplicate) copy = probe.assetId
      else void this.transport.abort(probe.session.id).catch(() => {})
    }
    if (copy === null || signal.aborted) return
    const sessionId = item.sessionId
    item.ctl?.abort()
    this.finish(item, 'duplicate', copy)
    if (sessionId) void this.transport.abort(sessionId).catch(() => {})
  }

  /**
   * Batches `POST /uploads/check` calls. Null: the library does not have it. Undefined: it could not be asked, which
   * is not an error, because the server looks again when the file is sent.
   */
  private checkKnown(sha: string): Promise<string | null | undefined> {
    return new Promise((resolve) => {
      this.checkQueue.push({ sha, resolve })
      if (this.options.checkBatchMs <= 0) queueMicrotask(() => void this.flushChecks())
      else this.checkTimer ??= setTimeout(() => void this.flushChecks(), this.options.checkBatchMs)
    })
  }

  private async flushChecks() {
    this.checkTimer = null
    const batch = this.checkQueue.splice(0, 1000)
    if (this.checkQueue.length > 0) this.checkTimer = setTimeout(() => void this.flushChecks(), 0)
    let known: Record<string, string> | null = null
    try {
      known = await this.transport.check([...new Set(batch.map((b) => b.sha))], { signal: new AbortController().signal })
    } catch {
      // `known` stays null.
    }
    for (const b of batch) b.resolve(known === null ? undefined : (known[b.sha] ?? null))
  }

  /** What a status answer means: finished, verifying, or fine to continue. Throws to restart a dead session. */
  private afterStatus(item: Item, s: SessionInfo): 'finished' | 'verifying' | 'continue' {
    if (s.state === 'complete' && s.assetId) {
      this.finish(item, s.duplicate ? 'duplicate' : 'done', s.assetId)
      return 'finished'
    }
    if (s.state === 'verifying') return 'verifying'
    if (s.state === 'failed' || s.state === 'aborted' || s.state === 'expired' || s.state === 'complete') {
      const changed = s.failure === 'part_mismatch' || s.failure === 'hash_mismatch'
      throw new RestartSignal(changed, { code: changed ? 'changed' : 'expired', retryable: true })
    }
    return 'continue'
  }

  /** Waits for the server to finish verifying a large file. */
  private async poll(item: Item, signal: AbortSignal) {
    this.setState(item, 'finishing')
    this.stopSearch(item) // the server is hashing the file itself
    this.pump()
    for (let asked = 1; ; asked++) {
      await sleep(this.options.pollMs, signal)
      // The check may have run out of tries. Completing again starts it once more; the file is not sent again.
      if (asked % NUDGE_EVERY === 0) {
        await this.call(item, signal, () => this.transport.complete(item.sessionId!, { signal })).catch((e: unknown) => {
          if (!(e instanceof AlreadyComplete)) throw e
        })
      }
      const session = await this.call(item, signal, () => this.transport.status(item.sessionId!, { signal }))
      if (this.afterStatus(item, session) === 'finished') return
    }
  }

  private async sendMissing(item: Item, signal: AbortSignal) {
    const count = Math.ceil(item.size / item.partSize)
    const queue: number[] = []
    for (let p = 1; p <= count; p++) if (!item.received.has(p)) queue.push(p)
    if (queue.length === 0) return

    const inner = new AbortController()
    const forward = () => inner.abort()
    signal.addEventListener('abort', forward, { once: true })
    let failure: unknown = null
    const lane = async () => {
      while (queue.length > 0 && failure === null) {
        const part = queue.shift()!
        const size = Math.min(item.partSize, item.size - (part - 1) * item.partSize)
        const ask = { size, large: this.isLarge(item) }
        await this.parts.acquire(ask, inner.signal)
        try {
          await this.sendPart(item, part, inner.signal)
        } finally {
          this.parts.release(ask)
        }
      }
    }
    const width = this.control ? LANES : this.options.partsPerFile
    const lanes = Array.from({ length: Math.min(width, queue.length) }, () =>
      lane().catch((e) => {
        // The first failure is the cause; the others are just the abort it triggers.
        if (failure === null) failure = e
        inner.abort()
      }),
    )
    await Promise.all(lanes)
    signal.removeEventListener('abort', forward)
    if (failure !== null) throw failure
  }

  /** The whole file in one request. False when it needs a session after all. */
  private async sendWhole(item: Item, signal: AbortSignal): Promise<boolean> {
    const ask = { size: item.size, large: false }
    item.meter.reset()
    item.meter.record(this.now(), 0)
    await this.parts.acquire(ask, signal)
    try {
      const { assetId, duplicate, restored } = await this.call(item, signal, () =>
        this.sending(item, 1, item.file!, signal, (onProgress) =>
          this.transport.sendWhole!(createRequest(item), item.file!, { signal, onProgress }).catch((e: unknown) => {
            if (!(e instanceof TransportError) || (e.kind === 'http' && e.status < 500)) throw e
            item.unanswered++
            // A proxy that does not let the file through may just hang up. A session sends it another way.
            if (e.kind === 'network' && this.online && item.unanswered >= MAX_UNANSWERED) throw new NeedsSession(false)
            throw e
          }),
        ),
      )
      this.wholeFailed = 0
      this.finish(item, this.copyOrSame(item, duplicate), assetId, restored)
      return true
    } catch (e) {
      if (!(e instanceof NeedsSession)) throw e
      // A connection that was gone for a moment is no reason for the next files not to try.
      if (e.said || ++this.wholeFailed >= MAX_WHOLE_FAILED) this.whole = false
      return false
    } finally {
      this.parts.release(ask)
    }
  }

  /** If a request that got no answer did arrive, the "copy" the library has is this same upload. */
  private copyOrSame(item: Item, duplicate: boolean): 'done' | 'duplicate' {
    return duplicate && item.unanswered === 0 ? 'duplicate' : 'done'
  }

  /** One request with bytes of a file: counts them while they go, and finds out why when it breaks off. */
  private async sending<T>(
    item: Item,
    part: number,
    body: Blob,
    signal: AbortSignal,
    request: (onProgress: (loaded: number) => void) => Promise<T>,
  ): Promise<T> {
    let gone = 0
    let goneAt = this.now()
    item.inflight.set(part, 0)
    try {
      const answer = await request((loaded) => {
        const bytes = Math.min(loaded, body.size)
        if (bytes > gone) {
          this.sent += bytes - gone
          gone = bytes
          goneAt = this.now()
        }
        item.inflight.set(part, bytes)
        this.progress(item)
      })
      this.through++
      // From three parts on, the server holds an answer back until it has the part before: that time says nothing.
      if (item.size <= 2 * (item.partSize || USUAL_PART)) this.answers.push(this.now() - goneAt)
      return answer
    } catch (e) {
      // A request also breaks off when the browser cannot read the file any more. Trying again would not help.
      if (e instanceof TransportError && e.kind === 'network' && !signal.aborted) {
        const unreadable = await body.slice(0, 1).arrayBuffer().then(() => false, isUnreadable)
        if (unreadable) throw new FatalError(UNREADABLE)
      }
      throw e
    } finally {
      item.inflight.delete(part)
    }
  }

  private async sendPart(item: Item, part: number, signal: AbortSignal) {
    const start = (part - 1) * item.partSize
    const end = Math.min(item.size, start + item.partSize)
    const length = end - start
    const sessionId = item.sessionId!
    const body = item.file!.slice(start, end)
    let tooEarly = false
    await this.call(item, signal, async () => {
      // The part before is being sent too (they start in order). Sending this one again sooner would be for nothing.
      while (tooEarly && !item.received.has(part - 1)) await sleep(EARLY_MS, signal)
      try {
        await this.sending(item, part, body, signal, (onProgress) =>
          this.transport.putPart(sessionId, part, body, { signal, onProgress }),
        )
        item.received.add(part)
        item.confirmed += length
      } catch (e) {
        tooEarly = e instanceof TransportError && e.code === 'previous_part_missing'
        throw e
      }
    })
    this.progress(item)
  }

  /** Runs a request with retries. Throws a signal for anything that is not worth retrying. */
  private async call<T>(item: Item, signal: AbortSignal, fn: () => Promise<T>): Promise<T> {
    let failures = 0
    /** Failures that this request had while others got through. */
    let own = 0
    let through = -1
    let waited = 0
    for (;;) {
      await this.whenReady(item, signal)
      try {
        const answer = await fn()
        this.aliveAt = this.now()
        return answer
      } catch (e) {
        if (signal.aborted) throw new AbortedError()
        if (!(e instanceof TransportError)) throw e
        if (e.code === NEEDS_SESSION) throw new NeedsSession(true)
        this.notice(e)
        const verdict = classify(e)
        switch (verdict.action) {
          case 'restart':
            throw new RestartSignal(verdict.resetHash, verdict.error)
          case 'fatal':
            throw new FatalError(verdict.error)
          case 'missing':
            throw new MissingParts(verdict.parts)
          case 'complete':
            throw new AlreadyComplete()
          case 'wait-storage':
            this.setStorage(verdict.problem)
            continue
          case 'wait-signin':
            this.setSignedIn(false)
            continue
        }
        // A request that failed while the browser is offline says nothing about the server.
        if (this.online && !(verdict.action === 'retry' && verdict.patient)) {
          failures++
          if (through !== this.through) own++
          through = this.through
        }
        const { attempts, lastingMs, errorMs } = this.options.retry
        const tries = verdict.error.code === 'network' ? attempts * NETWORK_TRIES : attempts
        // Waiting is counted, not time that passed: a laptop may have been asleep.
        if (own >= tries || waited >= (e.status === 500 ? errorMs : lastingMs)) {
          throw new FatalError({ ...verdict.error, retryable: true })
        }
        const delay = this.backoff(Math.max(1, failures), e.retryAfterMs)
        if (failures > 0) waited += delay
        item.waiting = verdict.error.code === 'starting' ? 'server' : 'retry'
        this.bump(true, item)
        try {
          await sleep(delay, signal)
        } finally {
          item.waiting = null
        }
      }
    }
  }

  private backoff(failures: number, retryAfterMs: number | undefined): number {
    if (retryAfterMs !== undefined) return Math.min(retryAfterMs, MAX_RETRY_AFTER_MS)
    const { baseMs, maxMs } = this.options.retry
    const exponential = Math.min(maxMs, baseMs * 2 ** (failures - 1))
    return exponential * (0.5 + this.random() * 0.5)
  }

  private holdingBack(): 'network' | 'signin' | 'storage' | null {
    if (!this.online) return 'network'
    if (!this.signedIn) return 'signin'
    return this.storage !== null ? 'storage' : null
  }

  /** Resolves once there is a network, a session and a bucket. */
  private whenReady(item: Item, signal: AbortSignal): Promise<void> {
    const reason = this.holdingBack()
    if (reason === null) return Promise.resolve()
    if (signal.aborted) return Promise.reject(new AbortedError())
    item.waiting = reason
    this.bump(true, item)
    return new Promise<void>((resolve, reject) => {
      const wake = () => {
        const still = this.holdingBack()
        if (still !== null) {
          item.waiting = still
          return this.bump(true, item)
        }
        cleanup()
        resolve()
      }
      const onAbort = () => {
        cleanup()
        reject(new AbortedError())
      }
      const cleanup = () => {
        this.waiters.delete(wake)
        signal.removeEventListener('abort', onAbort)
        if (item.waiting === 'network' || item.waiting === 'signin' || item.waiting === 'storage') item.waiting = null
        this.bump(true, item)
      }
      this.waiters.add(wake)
      signal.addEventListener('abort', onAbort, { once: true })
    })
  }

  // --- item state -------------------------------------------------------------------------------------------

  private newItem(f: Pick<Item, 'id' | 'name' | 'size' | 'type' | 'lastModified' | 'relativePath' | 'file'>): Item {
    const item: Item = {
      ...f,
      state: 'queued',
      error: null,
      assetId: null,
      restored: false,
      batch: null,
      albumId: null,
      sessionId: null,
      partSize: 0,
      expiresAt: null,
      received: new Set(),
      confirmed: 0,
      inflight: new Map(),
      sha256: null,
      fingerprint: null,
      needsVerify: false,
      restarts: 0,
      waiting: null,
      ctl: null,
      running: false,
      cancelled: false,
      ahead: null,
      checked: false,
      unanswered: 0,
      search: null,
      meter: new SpeedMeter(),
      createdAt: this.now(),
      view: null,
    }
    this.items.set(item.id, item)
    return item
  }

  private setState(item: Item, state: UploadState) {
    if (item.state === state || item.state === 'paused' || item.cancelled || FINISHED.includes(item.state)) return
    item.state = state
    if (state !== 'uploading') item.meter.reset()
    this.bump(true, item)
  }

  private adopt(item: Item, session: SessionInfo) {
    item.sessionId = session.id
    item.partSize = session.partSize
    item.expiresAt = session.expiresAt ? Date.parse(session.expiresAt) : null
    item.received = new Set(session.receivedParts)
    item.confirmed = bytesOfParts(item.size, item.partSize, item.received)
    item.inflight.clear()
    item.meter.reset()
    item.meter.record(this.now(), item.confirmed)
    this.bump(true, item)
  }

  /** Forgets the session (the server's or a stale one). `abortRemote` also deletes it on the server. */
  private dropSession(item: Item, resetHash: boolean, abortRemote: boolean) {
    if (item.sessionId && abortRemote) void this.transport.abort(item.sessionId).catch(() => {})
    item.sessionId = null
    item.expiresAt = null
    item.partSize = 0
    item.received = new Set()
    item.confirmed = 0
    item.inflight.clear()
    item.meter.reset()
    if (resetHash) {
      this.stopSearch(item)
      item.checked = false
      item.sha256 = null
      item.fingerprint = null
    }
    this.persist(item)
    this.bump(true, item)
  }

  private persist(item: Item) {
    if (!item.cancelled) void this.store.put(this.record(item))
  }

  private record(item: Item): QueueRecord {
    return {
      id: item.id,
      name: item.name,
      size: item.size,
      lastModified: item.lastModified,
      type: item.type,
      relativePath: item.relativePath,
      sessionId: item.sessionId,
      partSize: item.partSize,
      // Without a session there is nothing to continue: the file is read, and looked for in the library, again.
      fingerprint: item.sessionId ? item.fingerprint : null,
      expiresAt: item.expiresAt,
      createdAt: item.createdAt,
      albumId: item.albumId,
    }
  }

  private finish(item: Item, state: 'done' | 'duplicate', assetId: string, restored = false) {
    if (item.cancelled || FINISHED.includes(item.state)) return
    this.stopSearch(item)
    item.state = state
    item.assetId = assetId
    item.restored = restored && state === 'duplicate'
    item.error = null
    item.waiting = null
    item.confirmed = item.size
    item.inflight.clear()
    item.meter.reset()
    void this.store.remove(item.id)
    this.bump(true, item)
    const finished: FinishedUpload = { id: item.id, assetId, albumId: item.albumId, state }
    if (this.finishListeners.size === 0 && item.albumId !== null) this.unheard.push(finished)
    for (const listener of [...this.finishListeners]) listener(finished)
  }

  private fail(item: Item, error: UploadError) {
    this.stopSearch(item)
    item.state = 'failed'
    item.error = error
    item.waiting = null
    item.inflight.clear()
    item.meter.reset()
    if (!error.retryable) {
      // Nothing to resume: free the server's side and the saved record.
      if (item.sessionId) void this.transport.abort(item.sessionId).catch(() => {})
      void this.store.remove(item.id)
      item.sessionId = null
    }
    this.bump(true, item)
  }

  private bytesDone(item: Item): number {
    if (FINISHED.includes(item.state)) return item.size
    let inflight = 0
    for (const n of item.inflight.values()) inflight += n
    return Math.min(item.size, item.confirmed + inflight)
  }

  private progress(item: Item) {
    item.meter.record(this.now(), this.bytesDone(item))
    this.bump(false, item)
  }

  // --- snapshots --------------------------------------------------------------------------------------------

  /** Marks the snapshot stale and tells listeners now, or at most once per throttle interval. */
  private bump(immediate: boolean, item?: Item) {
    this.version++
    if (item) item.view = null
    if (immediate) return this.notify()
    const wait = this.options.progressThrottleMs - (this.now() - this.lastNotify)
    if (wait <= 0) return this.notify()
    this.notifyTimer ??= setTimeout(() => this.notify(), wait)
  }

  private notify() {
    if (this.notifyTimer) clearTimeout(this.notifyTimer)
    this.notifyTimer = null
    this.lastNotify = this.now()
    for (const listener of [...this.listeners]) listener()
  }

  /** While something moves, refresh once a second so the speed falls to zero when data stops. */
  private updateTicker() {
    const moving = [...this.items.values()].some((i) => i.state === 'uploading' || i.state === 'hashing')
    if (moving && !this.ticker) {
      this.lastLook = this.now()
      this.sent = 0
      this.answers = []
      this.ticker = setInterval(() => {
        const any = [...this.items.values()].some((i) => i.state === 'uploading' || i.state === 'hashing')
        if (!any) {
          clearInterval(this.ticker!)
          this.ticker = null
        }
        this.look()
        // Speed and ETA depend on the clock, so the views of moving files are rebuilt.
        for (const i of this.items.values()) if (i.state === 'uploading') i.view = null
        this.bump(true)
      }, 1000)
    }
  }

  private view(item: Item, now: number): UploadItemView {
    const bytesDone = this.bytesDone(item)
    const speed = item.state === 'uploading' && !item.waiting ? item.meter.rate(now) : 0
    const finished = FINISHED.includes(item.state)
    return {
      id: item.id,
      name: item.name,
      relativePath: item.relativePath,
      size: item.size,
      type: item.type,
      state: item.state,
      bytesDone,
      percent: finished ? 100 : item.size > 0 ? Math.min(99, Math.floor((bytesDone / item.size) * 100)) : 0,
      speed,
      etaSeconds: speed > 0 ? Math.ceil((item.size - bytesDone) / speed) : null,
      error: item.error,
      assetId: item.assetId,
      restored: item.restored,
      batch: item.batch,
      albumId: item.albumId,
      waiting: item.waiting ?? (item.state === 'queued' && this.storage !== null ? 'storage' : null),
      partsDone: item.received.size,
      partsTotal: item.partSize > 0 ? Math.ceil(item.size / item.partSize) : 0,
      file: item.file,
    }
  }

  private buildSnapshot(): UploadSnapshot {
    const now = this.now()
    const items = [...this.items.values()].map((item) => (item.view ??= this.view(item, now)))
    const s = emptySummary()
    s.total = items.length
    for (const v of items) {
      switch (v.state) {
        case 'queued':
          s.queued++
          break
        case 'hashing':
        case 'uploading':
        case 'finishing':
          s.active++
          break
        case 'paused':
          s.paused++
          break
        case 'done':
          s.done++
          break
        case 'duplicate':
          s.duplicate++
          if (v.restored) s.restored!++
          break
        case 'failed':
          s.failed++
          continue
        case 'interrupted':
          s.interrupted++
          continue
      }
      s.bytesTotal += v.size
      s.bytesDone += v.bytesDone
      s.speed += v.speed
    }
    s.busy = s.queued + s.active > 0
    s.percent = s.bytesTotal > 0 ? (s.bytesDone >= s.bytesTotal ? 100 : Math.floor((s.bytesDone / s.bytesTotal) * 100)) : 0
    s.etaSeconds = s.speed > 0 ? Math.ceil((s.bytesTotal - s.bytesDone) / s.speed) : null
    s.offline = !this.online && s.busy
    s.storage = this.storage
    return { items, summary: s }
  }
}

function createRequest(item: Item): CreateRequest {
  return {
    fileName: item.name,
    size: item.size,
    mime: item.type,
    sha256: item.sha256 ?? undefined,
    lastModified: item.lastModified || undefined,
    relativePath: item.relativePath ?? undefined,
  }
}

function emptySummary(): UploadSummary {
  return {
    total: 0,
    queued: 0,
    active: 0,
    paused: 0,
    done: 0,
    duplicate: 0,
    restored: 0,
    failed: 0,
    interrupted: 0,
    busy: false,
    bytesTotal: 0,
    bytesDone: 0,
    percent: 0,
    speed: 0,
    etaSeconds: null,
    offline: false,
    storage: null,
  }
}

function randomId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') return crypto.randomUUID()
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('')
}
