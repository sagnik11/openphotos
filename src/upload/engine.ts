/**
 * The upload engine (OP-024). Framework-free: it knows files, a transport, a hasher and a queue store, and
 * publishes immutable snapshots for a UI to render. See docs in README ("Uploading") and the PR for the design.
 *
 *  - A queue of files. `maxFiles` run at once, each with `partsPerFile` parts in flight, and never more than
 *    `maxParts` part requests across all files.
 *  - Per file: hash (worker) -> create session (a known hash ends here as a duplicate) -> send missing parts
 *    -> complete (poll while the server verifies).
 *  - Failures: network errors, 5xx and 429 retry with exponential backoff and jitter (Retry-After wins);
 *    409/410/404 on a session start a new session; 413/415 are final; offline waits for the `online` event.
 *  - No bucket to store files in (`setStorage`, or a 503 that says so): nothing is sent and nothing fails. Every
 *    file waits until the bucket is there; the app tells the engine when it is.
 *  - Resume: the session id and a content fingerprint are saved in a QueueStore. After a reload the file is
 *    gone, so the item is `interrupted` until the user selects it again; `add` recognises it, checks the
 *    fingerprint, asks the server which parts it has and sends only the others.
 */
import { AbortedError, TransportError, type SessionInfo, type UploadTransport } from './transport'
import type { Hasher } from './hasher'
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
 * What a file waits for: the network, a bucket to go to, the server to answer (`server`: it is probably starting), or
 * the next try of a request that failed.
 */
export type Waiting = 'network' | 'storage' | 'server' | 'retry'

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
  /** Files uploading at once. Default 3. */
  maxFiles: number
  /** Parts in flight per file. Default 2. */
  partsPerFile: number
  /** Part requests in flight across all files. Default `maxFiles * partsPerFile`. */
  maxParts: number
  retry: {
    /** Failed requests tolerated before the file fails. Default 7. */
    attempts: number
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

export type UploadInput = File | { file: File; relativePath?: string | null }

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
  maxFiles: 3,
  partsPerFile: 2,
  maxParts: 6,
  retry: { attempts: 7, baseMs: 1000, maxMs: 30_000 },
  maxRestarts: 3,
  checkBatchMs: 50,
  pollMs: 2000,
  progressThrottleMs: 150,
}

const SPEED_WINDOW_MS = 5000
const SPEED_STALL_MS = 3000
const MAX_RETRY_AFTER_MS = 5 * 60_000
const MAX_MISSING_ROUNDS = 3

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

class Semaphore {
  private used = 0
  private readonly waiters: Array<() => void> = []
  private readonly limit: number
  constructor(limit: number) {
    this.limit = limit
  }

  acquire(signal: AbortSignal): Promise<void> {
    if (signal.aborted) return Promise.reject(new AbortedError())
    if (this.used < this.limit) {
      this.used++
      return Promise.resolve()
    }
    return new Promise<void>((resolve, reject) => {
      const grant = () => {
        signal.removeEventListener('abort', onAbort)
        resolve()
      }
      const onAbort = () => {
        const at = this.waiters.indexOf(grant)
        if (at !== -1) this.waiters.splice(at, 1)
        reject(new AbortedError())
      }
      this.waiters.push(grant)
      signal.addEventListener('abort', onAbort, { once: true })
    })
  }

  release() {
    const next = this.waiters.shift()
    if (next) next() // the permit passes straight to the waiter
    else this.used--
  }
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

type Verdict =
  | { action: 'retry'; error: UploadError }
  | { action: 'wait-storage'; problem: StorageProblem }
  | { action: 'restart'; resetHash: boolean; error: UploadError }
  | { action: 'fatal'; error: UploadError }
  | { action: 'missing'; parts: number[] }
  | { action: 'complete' }

/** Codes of `KeyLifecycleError` (server/src/openphotos/keys) and of a server that refuses to run without its key. */
const KEY_PROBLEM = /^(master_key|keys?|envelope)_/

/** Decides what a failed request means for the file. Exported for tests. */
export function classify(e: TransportError): Verdict {
  const { status, code } = e
  const message = e.kind === 'http' ? e.message : undefined
  const base = { message, status: status || undefined }
  if (e.kind === 'network') return { action: 'retry', error: { code: 'network', retryable: true } }
  if (status === 503 && code === 'storage_not_configured') return { action: 'wait-storage', problem: 'not_connected' }
  if (status === 503 && code === 'credentials_unreadable') return { action: 'wait-storage', problem: 'unreadable' }
  if (status === 503 && code === 'storage_unavailable') return { action: 'retry', error: { code: 'bucket', ...base, retryable: true } }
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
  if (status === 401 || status === 403) return { action: 'fatal', error: { code: 'auth', ...base, retryable: true } }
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
  private readonly sem: Semaphore
  private readonly listeners = new Set<() => void>()
  private readonly finishListeners = new Set<(finished: FinishedUpload) => void>()
  /** Files held back by `online` or `storage`, to look again when either changes. */
  private readonly waiters = new Set<() => void>()
  private online: boolean
  private storage: StorageProblem | null = null
  private checkQueue: Array<{ sha: string; resolve: (assetId: string | null) => void }> = []
  private checkTimer: ReturnType<typeof setTimeout> | null = null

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
      retry: { ...DEFAULT_OPTIONS.retry, ...o.retry },
    }
    this.transport = deps.transport
    this.hasher = deps.hasher
    this.store = deps.store
    this.now = deps.now ?? Date.now
    this.random = deps.random ?? Math.random
    this.makeId = deps.makeId ?? randomId
    this.sem = new Semaphore(this.options.maxParts)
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

  /** Loads uploads that were interrupted by a reload. They wait, without a file, until it is selected again. */
  async restore(): Promise<void> {
    const records = await this.store.list()
    const now = this.now()
    // The server knows which sessions are still open; a record for any other one is stale. If the
    // server cannot be asked, keep the records: resuming will find out.
    let open: Set<string> | null = null
    try {
      open = new Set((await this.transport.list({ signal: new AbortController().signal })).map((s) => s.id))
    } catch {
      open = null
    }
    for (const r of records) {
      if (this.items.has(r.id)) continue
      if (open && !open.has(r.sessionId)) {
        void this.store.remove(r.id)
        continue
      }
      if (r.expiresAt !== null && r.expiresAt < now) {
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
    }
    this.bump(true)
  }

  /**
   * Queues files. A file that matches an interrupted upload (same name, size and modified time) takes that
   * upload's place and resumes it, once its content fingerprint agrees. Returns how many were new and resumed.
   * With `albumId`, each file is added to that album when it finishes (see `onFinished`); the album is kept
   * with the queue record, so an upload resumed after a reload still goes there.
   */
  add(inputs: UploadInput[], options: { albumId?: string | null } = {}): { added: number; resumed: number } {
    const albumId = options.albumId ?? null
    let added = 0
    let resumed = 0
    for (const input of inputs) {
      const file = input instanceof File ? input : input.file
      const relativePath = input instanceof File ? null : (input.relativePath ?? null)
      const match = [...this.items.values()].find(
        (i) => i.state === 'interrupted' && i.name === file.name && i.size === file.size && i.lastModified === file.lastModified,
      )
      if (match) {
        match.file = file
        match.type = file.type || match.type
        match.needsVerify = true
        if (albumId) match.albumId = albumId
        match.state = 'queued'
        match.view = null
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
      item.state = 'queued'
      added++
    }
    this.bump(true)
    this.pump()
    return { added, resumed }
  }

  pause(id: string) {
    const item = this.items.get(id)
    if (!item || !['queued', 'hashing', 'uploading', 'finishing'].includes(item.state)) return
    item.state = 'paused'
    item.waiting = null
    item.inflight.clear()
    item.meter.reset()
    item.ctl?.abort()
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
    if (this.storage !== null) return this.updateTicker()
    let running = [...this.items.values()].filter((i) => i.running).length
    for (const item of this.items.values()) {
      if (running >= this.options.maxFiles) break
      if (item.state !== 'queued' || item.running || !item.file) continue
      running++
      void this.run(item)
    }
    this.updateTicker()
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
    const file = item.file!

    if (item.sessionId && item.needsVerify) {
      this.setState(item, 'hashing')
      const { fingerprint } = await this.hasher.hash(file, { signal, wantSha: false })
      item.needsVerify = false
      // A different file with the same name, size and date: its old session is not ours to continue.
      if (fingerprint !== item.fingerprint) this.dropSession(item, true, true)
    }

    let verifying = false
    if (!item.sessionId) {
      if (item.fingerprint === null) {
        this.setState(item, 'hashing')
        const hashed = await this.hasher.hash(file, { signal, wantSha: true })
        item.sha256 = hashed.sha256
        item.fingerprint = hashed.fingerprint
      }
      this.setState(item, 'uploading')
      // Ask in bulk first: a known file costs no session at all.
      if (item.sha256) {
        const known = await this.checkKnown(item.sha256)
        if (signal.aborted) throw new AbortedError()
        if (known) return this.finish(item, 'duplicate', known)
      }
      const created = await this.call(item, signal, () =>
        this.transport.create(
          {
            fileName: item.name,
            size: item.size,
            mime: item.type,
            sha256: item.sha256 ?? undefined,
            lastModified: item.lastModified || undefined,
            relativePath: item.relativePath ?? undefined,
          },
          { signal },
        ),
      )
      if (created.duplicate) return this.finish(item, 'duplicate', created.assetId)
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

    for (let round = 0; ; round++) {
      await this.sendMissing(item, signal)
      try {
        const result = await this.call(item, signal, () => this.transport.complete(item.sessionId!, { signal }))
        if (result.state === 'complete') {
          return this.finish(item, result.duplicate ? 'duplicate' : 'done', result.assetId)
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

  /** Batches `POST /uploads/check` calls. A failed check is not an error: creating the session dedupes too. */
  private checkKnown(sha: string): Promise<string | null> {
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
    let known: Record<string, string> = {}
    try {
      known = await this.transport.check([...new Set(batch.map((b) => b.sha))], { signal: new AbortController().signal })
    } catch {
      known = {}
    }
    for (const b of batch) b.resolve(known[b.sha] ?? null)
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
    for (;;) {
      await sleep(this.options.pollMs, signal)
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
        await this.sem.acquire(inner.signal)
        try {
          await this.sendPart(item, part, inner.signal)
        } finally {
          this.sem.release()
        }
      }
    }
    const lanes = Array.from({ length: Math.min(this.options.partsPerFile, queue.length) }, () =>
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

  private async sendPart(item: Item, part: number, signal: AbortSignal) {
    const start = (part - 1) * item.partSize
    const end = Math.min(item.size, start + item.partSize)
    const length = end - start
    const sessionId = item.sessionId!
    await this.call(item, signal, async () => {
      item.inflight.set(part, 0)
      try {
        await this.transport.putPart(sessionId, part, item.file!.slice(start, end), {
          signal,
          onProgress: (loaded) => {
            item.inflight.set(part, Math.min(loaded, length))
            this.progress(item)
          },
        })
        item.received.add(part)
        item.confirmed += length
      } finally {
        item.inflight.delete(part)
      }
    })
    this.progress(item)
  }

  /** Runs a request with retries. Throws a signal for anything that is not worth retrying. */
  private async call<T>(item: Item, signal: AbortSignal, fn: () => Promise<T>): Promise<T> {
    let failures = 0
    for (;;) {
      await this.whenReady(item, signal)
      try {
        return await fn()
      } catch (e) {
        if (signal.aborted) throw new AbortedError()
        if (!(e instanceof TransportError)) throw e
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
        }
        // A request that failed while the browser is offline says nothing about the server.
        if (this.online) failures++
        if (failures >= this.options.retry.attempts) throw new FatalError({ ...verdict.error, retryable: true })
        item.waiting = verdict.error.code === 'starting' ? 'server' : 'retry'
        this.bump(true, item)
        try {
          await sleep(this.backoff(Math.max(1, failures), e.retryAfterMs), signal)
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

  private holdingBack(): 'network' | 'storage' | null {
    if (!this.online) return 'network'
    return this.storage !== null ? 'storage' : null
  }

  /** Resolves once there is a network and a bucket. */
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
        if (item.waiting === 'network' || item.waiting === 'storage') item.waiting = null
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
      meter: new SpeedMeter(),
      createdAt: this.now(),
      view: null,
    }
    this.items.set(item.id, item)
    return item
  }

  private setState(item: Item, state: UploadState) {
    if (item.state === state || item.state === 'paused' || item.cancelled) return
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
    if (item.sessionId) {
      if (abortRemote) void this.transport.abort(item.sessionId).catch(() => {})
      void this.store.remove(item.id)
    }
    item.sessionId = null
    item.partSize = 0
    item.received = new Set()
    item.confirmed = 0
    item.inflight.clear()
    item.meter.reset()
    if (resetHash) {
      item.sha256 = null
      item.fingerprint = null
    }
    this.bump(true, item)
  }

  private persist(item: Item) {
    if (!item.sessionId || !item.fingerprint) return
    const record: QueueRecord = {
      id: item.id,
      name: item.name,
      size: item.size,
      lastModified: item.lastModified,
      type: item.type,
      relativePath: item.relativePath,
      sessionId: item.sessionId,
      partSize: item.partSize,
      fingerprint: item.fingerprint,
      expiresAt: item.expiresAt,
      createdAt: item.createdAt,
      albumId: item.albumId,
    }
    void this.store.put(record)
  }

  private finish(item: Item, state: 'done' | 'duplicate', assetId: string) {
    if (item.cancelled) return
    item.state = state
    item.assetId = assetId
    item.error = null
    item.waiting = null
    item.confirmed = item.size
    item.inflight.clear()
    item.meter.reset()
    void this.store.remove(item.id)
    this.bump(true, item)
    const finished: FinishedUpload = { id: item.id, assetId, albumId: item.albumId, state }
    for (const listener of [...this.finishListeners]) listener(finished)
  }

  private fail(item: Item, error: UploadError) {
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
      this.ticker = setInterval(() => {
        const any = [...this.items.values()].some((i) => i.state === 'uploading' || i.state === 'hashing')
        if (!any) {
          clearInterval(this.ticker!)
          this.ticker = null
        }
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

function emptySummary(): UploadSummary {
  return {
    total: 0,
    queued: 0,
    active: 0,
    paused: 0,
    done: 0,
    duplicate: 0,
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
