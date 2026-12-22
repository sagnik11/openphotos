import type { Hasher } from './hasher'
import {
  AbortedError,
  TransportError,
  type CompleteResult,
  type CreateRequest,
  type CreateResult,
  type SessionInfo,
  type UploadTransport,
} from './transport'

/** Test doubles for the upload engine. Not imported by app code. */

export type HeldPart = {
  id: string
  part: number
  signal: AbortSignal
  length: number
  progress: (loaded: number) => void
  release: () => void
  fail: (error: unknown) => void
}

export class FakeTransport implements UploadTransport {
  partSize = 10
  hold = false
  private nextId = 1
  readonly created: CreateRequest[] = []
  readonly statusCalls: string[] = []
  readonly completed: string[] = []
  readonly aborted: string[] = []
  readonly checkCalls: string[][] = []
  readonly putLog: Array<{ id: string; part: number }> = []
  readonly held: HeldPart[] = []
  readonly sessions = new Map<string, { received: Set<number>; size: number; state: SessionInfo['state'] }>()
  known: Record<string, string> = {}
  duplicateShas = new Set<string>()
  open: SessionInfo[] = []
  inFlight = 0
  maxInFlight = 0
  /** Return an error to fail this attempt of a part. `attempt` counts from 1 per (session, part). */
  partBehavior: (id: string, part: number, attempt: number) => TransportError | undefined = () => undefined
  completeBehavior: (id: string, call: number) => CompleteResult | TransportError = () => ({
    state: 'complete',
    assetId: 'asset-1',
    duplicate: false,
  })
  private attempts = new Map<string, number>()
  private completeCalls = 0

  info(id: string): SessionInfo {
    const s = this.sessions.get(id)!
    return {
      id,
      state: s.state,
      partSize: this.partSize,
      receivedParts: [...s.received].sort((a, b) => a - b),
      expiresAt: null,
      assetId: s.state === 'complete' ? 'asset-1' : null,
      duplicate: false,
      failure: null,
    }
  }

  /** Makes a session exist on the "server", with some parts already stored. */
  seed(id: string, size: number, received: number[], state: SessionInfo['state'] = 'uploading') {
    this.sessions.set(id, { received: new Set(received), size, state })
  }

  async create(request: CreateRequest): Promise<CreateResult> {
    this.created.push(request)
    if (request.sha256 && this.duplicateShas.has(request.sha256)) return { duplicate: true, assetId: 'existing' }
    const id = `s${this.nextId++}`
    this.seed(id, request.size, [])
    return { duplicate: false, session: this.info(id) }
  }

  async check(hashes: string[]): Promise<Record<string, string>> {
    this.checkCalls.push(hashes)
    return Object.fromEntries(hashes.filter((h) => h in this.known).map((h) => [h, this.known[h]]))
  }

  async list(): Promise<SessionInfo[]> {
    return this.open
  }

  async status(id: string): Promise<SessionInfo> {
    this.statusCalls.push(id)
    if (!this.sessions.has(id)) throw new TransportError('http', { status: 404, code: 'upload_not_found' })
    return this.info(id)
  }

  async putPart(
    id: string,
    part: number,
    body: Blob,
    { signal, onProgress }: { signal: AbortSignal; onProgress: (loaded: number) => void },
  ): Promise<{ size: number }> {
    this.putLog.push({ id, part })
    const key = `${id}/${part}`
    const attempt = (this.attempts.get(key) ?? 0) + 1
    this.attempts.set(key, attempt)
    this.inFlight++
    this.maxInFlight = Math.max(this.maxInFlight, this.inFlight)
    try {
      const failure = this.partBehavior(id, part, attempt)
      if (failure) throw failure
      if (this.hold) {
        await new Promise<void>((resolve, reject) => {
          const held: HeldPart = {
            id,
            part,
            signal,
            length: body.size,
            progress: onProgress,
            release: () => {
              this.held.splice(this.held.indexOf(held), 1)
              resolve()
            },
            fail: (e) => {
              this.held.splice(this.held.indexOf(held), 1)
              reject(e)
            },
          }
          this.held.push(held)
          signal.addEventListener('abort', () => {
            const at = this.held.indexOf(held)
            if (at !== -1) this.held.splice(at, 1)
            reject(new AbortedError())
          })
        })
      } else {
        await Promise.resolve()
      }
      this.sessions.get(id)?.received.add(part)
      return { size: body.size }
    } finally {
      this.inFlight--
    }
  }

  async complete(id: string): Promise<CompleteResult> {
    this.completed.push(id)
    const result = this.completeBehavior(id, ++this.completeCalls)
    if (result instanceof TransportError) throw result
    if (result.state === 'complete') {
      const s = this.sessions.get(id)
      if (s) s.state = 'complete'
    }
    return result
  }

  async abort(id: string): Promise<void> {
    this.aborted.push(id)
    this.sessions.delete(id)
  }
}

export class FakeHasher implements Hasher {
  calls: Array<{ name: string; wantSha: boolean }> = []
  async hash(file: File, { wantSha }: { wantSha: boolean }) {
    this.calls.push({ name: file.name, wantSha })
    return { sha256: wantSha ? `sha-${file.name}` : null, fingerprint: `fp-${file.name}-${file.size}` }
  }
}

export const makeFile = (name: string, size: number, lastModified = 1_700_000_000_000) =>
  new File([new Uint8Array(size)], name, { type: 'image/jpeg', lastModified })

/** A server that also takes small files in one request. */
export class WholeTransport extends FakeTransport {
  readonly whole: string[] = []
  /** Files whose request waits until the test calls `release`. */
  holdWhole = false
  readonly heldWhole: Array<{ name: string; release: () => void }> = []
  wholeBehavior: (name: string, attempt: number) => { assetId: string; duplicate: boolean; restored?: boolean } | TransportError = (name) => ({
    assetId: `asset-${name}`,
    duplicate: false,
  })

  async sendWhole(request: CreateRequest) {
    this.whole.push(request.fileName)
    if (this.holdWhole) {
      await new Promise<void>((release) => this.heldWhole.push({ name: request.fileName, release }))
    }
    const attempt = this.whole.filter((name) => name === request.fileName).length
    const result = this.wholeBehavior(request.fileName, attempt)
    if (result instanceof TransportError) throw result
    return result
  }
}

/** A file of any size that holds no bytes in memory: what is read from it is zeros, a slice at a time. */
export class HugeFile extends File {
  /** The largest piece anyone asked the bytes of. */
  largestRead = 0
  /** Set it, and reading fails the way a browser fails for a file that is gone or changed. */
  gone = false
  private readonly total: number

  constructor(name: string, bytes: number, lastModified = 1_700_000_000_000) {
    super([], name, { type: 'video/quicktime', lastModified })
    this.total = bytes
  }

  override get size() {
    return this.total
  }

  override slice(start = 0, end = this.total): Blob {
    const size = Math.max(0, Math.min(end, this.total) - start)
    return {
      size,
      arrayBuffer: async () => {
        this.largestRead = Math.max(this.largestRead, size)
        if (this.gone) throw new DOMException('gone', 'NotReadableError')
        return new ArrayBuffer(size)
      },
      slice: (from = 0, to = size) => this.slice(start + from, Math.min(end, start + to)),
    } as Blob
  }

  override arrayBuffer(): Promise<ArrayBuffer> {
    return this.slice().arrayBuffer()
  }
}
