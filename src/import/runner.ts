import { isApiError } from '../api/http'
import { transferActivity } from '../export/activity'
import { pause } from '../export/savers'
import type { UploadEngine, UploadErrorCode } from '../upload/engine'
import { albumParts, factsFor, HASHES, importApi, PHOTO_BATCH, type ImportApi, type PhotoFacts } from './api'
import { scan, type ImportPhoto, type Scan } from './scan'

/**
 * Imports an export or a folder (OP-064). The photos go through the upload engine, like any upload, a few at a time;
 * then what the user had done to them is put back, and at the end the albums.
 *
 * It lives outside the page, so it goes on while the user looks at something else. A reload ends it (the browser forgets
 * the chosen files), and choosing the same files again goes on where it stopped: photos that are in the library are
 * found by their hash without reading them, half a file is resumed by the engine, and everything else is only added
 * where it is missing.
 */
export type Step = 'checking' | 'uploading' | 'albums'

export type PhotoFailure = { path: string; code: UploadErrorCode | 'unreadable' | 'cancelled' }

export type Counts = {
  uploaded: number
  /** Found in the library, so not uploaded. */
  already: number
  /** Bytes of the photos that are done and of those on their way. */
  bytes: number
  failed: PhotoFailure[]
  /** Photos whose favorite, date or place could not be put back. */
  withoutFacts: number
  /** Photos whose content is not what their sidecar says: a damaged copy, or one that was edited since. */
  different: string[]
  albums: number
  albumsFailed: string[]
}

export type ImportState =
  | { phase: 'idle' }
  | { phase: 'reading'; done: number; total: number }
  | { phase: 'ready'; scan: Scan }
  | { phase: 'running'; scan: Scan; step: Step; counts: Counts }
  | { phase: 'finished'; scan: Scan; counts: Counts; stopped: boolean }

export type ImportDeps = {
  engine: Pick<UploadEngine, 'add' | 'cancel' | 'subscribe' | 'getSnapshot' | 'onFinished'>
  api?: ImportApi
  /** Waits before each new try of a request. */
  retryMs?: number[]
  online?: () => boolean
  read?: typeof scan
}

const RETRY_MS = [1_000, 3_000, 10_000, 30_000, 60_000]
/**
 * Files handed to the engine at the same time. It decides how many of them are sent at once (up to 8), and sends photos
 * past large videos, so it needs a good number to choose from.
 */
const WINDOW = 32

const none = (): Counts => ({ uploaded: 0, already: 0, bytes: 0, failed: [], withoutFacts: 0, different: [], albums: 0, albumsFailed: [] })

type Outcome = { assetId: string; already: boolean } | { failed: PhotoFailure['code'] }

function* batches<T>(items: T[], size: number) {
  for (let at = 0; at < items.length; at += size) yield items.slice(at, at + size)
}

/** Whether the same request may work later. */
const isPassing = (error: unknown) =>
  isApiError(error) && (error.network || error.status >= 500 || error.status === 429 || error.status === 408)

export class ImportRunner {
  private readonly deps: Required<ImportDeps>
  private readonly listeners = new Set<() => void>()
  private state: ImportState = { phase: 'idle' }
  private abort = new AbortController()
  private counts = none()
  /** Asset ids by the hash in the sidecar. */
  private assets = new Map<string, string>()

  constructor(deps: ImportDeps) {
    this.deps = { api: importApi, retryMs: RETRY_MS, online: () => navigator.onLine, read: scan, ...deps }
  }

  getSnapshot = () => this.state
  subscribe = (listener: () => void) => {
    this.listeners.add(listener)
    return () => void this.listeners.delete(listener)
  }

  /** Reads what the user chose. Nothing is uploaded yet. */
  async choose(files: File[]) {
    if (this.state.phase === 'running' || files.length === 0) return
    this.abort.abort()
    const { signal } = (this.abort = new AbortController())
    let shown = 0
    this.set({ phase: 'reading', done: 0, total: 0 })
    try {
      const found = await this.deps.read(files, signal, (done, total) => {
        const now = Date.now()
        if (signal.aborted || (now - shown < 100 && done < total)) return
        shown = now
        this.set({ phase: 'reading', done, total })
      })
      if (!signal.aborted) this.set({ phase: 'ready', scan: found })
    } catch (error) {
      if (signal.aborted) return
      this.set({ phase: 'idle' })
      throw error
    }
  }

  /** Forgets the chosen files; what is in the library stays there. */
  clear() {
    this.abort.abort()
    if (this.state.phase !== 'running') this.set({ phase: 'idle' })
  }

  stop() {
    if (this.state.phase === 'running') this.abort.abort()
  }

  /** Imports what was read. Once finished it tries again what failed: the rest is found in the library. */
  async start() {
    if (this.state.phase !== 'ready' && this.state.phase !== 'finished') return
    const found = this.state.scan
    const { signal } = (this.abort = new AbortController())
    this.counts = none()
    this.assets.clear()
    transferActivity.set('import', true)
    try {
      this.show(found, 'checking')
      const left = await this.known(found, signal)
      this.show(found, 'uploading')
      await this.upload(found, left, signal)
      this.show(found, 'albums')
      await this.albums(found, signal)
    } catch (error) {
      if (!signal.aborted) throw error
    } finally {
      transferActivity.set('import', false)
      this.set({ phase: 'finished', scan: found, counts: { ...this.counts }, stopped: signal.aborted })
    }
  }

  // --- Steps ---------------------------------------------------------------------------------------------------

  /** Asks which photos the library has, by the hashes in their sidecars, and restores those. Returns the others. */
  private async known(found: Scan, signal: AbortSignal): Promise<ImportPhoto[]> {
    for (const batch of batches(found.photos.filter((p) => p.sha256 !== null), HASHES)) await this.lookUp(batch, signal)
    const here: PhotoFacts[] = []
    const left: ImportPhoto[] = []
    for (const photo of found.photos) {
      const assetId = photo.sha256 && this.assets.get(photo.sha256)
      if (assetId) {
        const facts = factsFor(assetId, photo.facts)
        if (facts) here.push(facts)
        this.counts.already++
        this.counts.bytes += photo.size
      } else left.push(photo)
    }
    for (const batch of batches(here, PHOTO_BATCH)) {
      await this.restore(batch, signal)
      this.show(found, 'checking')
    }
    return left
  }

  /** Learns the assets of these photos by hash. False without an answer. */
  private async lookUp(photos: ImportPhoto[], signal: AbortSignal): Promise<boolean> {
    try {
      const known = await this.request(() => this.deps.api.known(photos.map((p) => p.sha256!), signal), signal)
      for (const [sha256, assetId] of Object.entries(known)) this.assets.set(sha256, assetId)
      return true
    } catch {
      // Then they are uploaded, and the server finds out the same.
      signal.throwIfAborted()
      return false
    }
  }

  private async upload(found: Scan, photos: ImportPhoto[], signal: AbortSignal) {
    const uploads = new Uploads(this.deps.engine, () => this.show(found, 'uploading', uploads.moving))
    let facts: PhotoFacts[] = []
    const sent: ImportPhoto[] = []
    let next = 0
    const lane = async () => {
      while (next < photos.length) {
        signal.throwIfAborted()
        const photo = photos[next++]!
        const outcome = await uploads.one(photo, signal)
        signal.throwIfAborted()
        if ('failed' in outcome) this.counts.failed.push({ path: photo.path, code: outcome.failed })
        else {
          this.counts[outcome.already ? 'already' : 'uploaded']++
          this.counts.bytes += photo.size
          if (photo.sha256) sent.push(photo)
          // The photo in the album is this one, even if it is no longer what the sidecar says.
          if (photo.sha256) this.assets.set(photo.sha256, outcome.assetId)
          const send = factsFor(outcome.assetId, photo.facts)
          if (send) facts.push(send)
        }
        this.show(found, 'uploading', uploads.moving)
        if (facts.length >= PHOTO_BATCH) {
          const batch = facts
          facts = []
          await this.restore(batch, signal)
        }
      }
    }
    try {
      await Promise.all(Array.from({ length: WINDOW }, lane))
    } finally {
      uploads.end()
    }
    if (facts.length) await this.restore(facts, signal)
    await this.compare(sent, signal)
  }

  /** Finds the uploaded photos whose content was not what their sidecar says: the library has no such hash. */
  private async compare(photos: ImportPhoto[], signal: AbortSignal) {
    const uploaded = new Map(this.assets)
    for (const batch of batches(photos, HASHES)) {
      for (const photo of batch) this.assets.delete(photo.sha256!)
      const answered = await this.lookUp(batch, signal)
      for (const photo of batch) {
        if (this.assets.has(photo.sha256!)) continue
        this.assets.set(photo.sha256!, uploaded.get(photo.sha256!)!)
        if (answered) this.counts.different.push(photo.path)
      }
    }
  }

  /** Puts favorites, dates and places back. One photo the server refuses does not hold up the others. */
  private async restore(photos: PhotoFacts[], signal: AbortSignal): Promise<void> {
    try {
      await this.request(() => this.deps.api.photos(photos, signal), signal)
    } catch (error) {
      signal.throwIfAborted()
      if (photos.length > 1 && isApiError(error) && error.status === 422) {
        const half = Math.ceil(photos.length / 2)
        await this.restore(photos.slice(0, half), signal)
        await this.restore(photos.slice(half), signal)
      } else this.counts.withoutFacts += photos.length
    }
  }

  private async albums(found: Scan, signal: AbortSignal) {
    for (const album of found.albums) {
      try {
        for (const part of albumParts(album, (sha256) => this.assets.get(sha256))) {
          await this.request(() => this.deps.api.album(part, signal), signal)
        }
        this.counts.albums++
      } catch {
        signal.throwIfAborted()
        this.counts.albumsFailed.push(album.name)
      }
      this.show(found, 'albums')
    }
  }

  /** Tries a request until it works, or fails in a way that waiting does not help. */
  private async request<T>(send: () => Promise<T>, signal: AbortSignal): Promise<T> {
    for (let attempt = 0; ; attempt++) {
      signal.throwIfAborted()
      try {
        return await send()
      } catch (error) {
        const delay = this.deps.retryMs[attempt]
        if (signal.aborted || delay === undefined || !isPassing(error)) throw error
        await pause(Math.max(delay, (isApiError(error) && error.retryAfterMs) || 0), signal)
        while (!this.deps.online()) await pause(1000, signal)
      }
    }
  }

  // --- State ---------------------------------------------------------------------------------------------------

  private show(found: Scan, step: Step, moving = 0) {
    this.set({ phase: 'running', scan: found, step, counts: { ...this.counts, bytes: this.counts.bytes + moving } })
  }

  private set(state: ImportState) {
    this.state = state
    for (const listener of [...this.listeners]) listener()
  }
}

/** Follows this import's files in the upload engine, which has the user's other uploads too. */
class Uploads {
  private readonly engine: ImportDeps['engine']
  private readonly waiting = new Map<string, { bytes: number; end: (outcome: Outcome) => void }>()
  private readonly leave: (() => void)[]

  constructor(engine: ImportDeps['engine'], onProgress: () => void) {
    this.engine = engine
    this.leave = [
      engine.onFinished(({ id, assetId, state }) => this.waiting.get(id)?.end({ assetId, already: state === 'duplicate' })),
      engine.subscribe(() => {
        if (this.waiting.size === 0) return
        const gone = new Set(this.waiting.keys())
        for (const item of engine.getSnapshot().items) {
          const file = this.waiting.get(item.id)
          if (!file) continue
          gone.delete(item.id)
          file.bytes = item.bytesDone
          if (item.state === 'failed') file.end({ failed: item.error?.code ?? 'unknown' })
        }
        // The user can take a file out of the upload list as well.
        for (const id of gone) this.waiting.get(id)?.end({ failed: 'cancelled' })
        onProgress()
      }),
    ]
  }

  get moving() {
    return [...this.waiting.values()].reduce((sum, file) => sum + file.bytes, 0)
  }

  async one(photo: ImportPhoto, signal: AbortSignal): Promise<Outcome> {
    let file: File
    try {
      // A file made of a slice of an archive on disk only points to it; nothing is copied into memory.
      file = new File([await photo.open()], photo.name, { type: photo.mime, lastModified: photo.modified })
    } catch {
      return { failed: 'unreadable' }
    }
    if (signal.aborted) return { failed: 'cancelled' }
    const [id] = this.engine.add([{ file, relativePath: photo.path }]).ids as [string]
    const cancel = () => this.engine.cancel(id)
    signal.addEventListener('abort', cancel, { once: true })
    const outcome = await new Promise<Outcome>((end) => this.waiting.set(id, { bytes: 0, end }))
    this.waiting.delete(id)
    signal.removeEventListener('abort', cancel)
    return outcome
  }

  end() {
    for (const leave of this.leave) leave()
  }
}

let current: { userId: string; engine: UploadEngine; runner: ImportRunner } | null = null

/** The signed-in user's import. Someone else signing in stops the previous one. */
export function importRunner(userId: string, engine: UploadEngine): ImportRunner {
  if (current?.userId !== userId || current.engine !== engine) {
    current?.runner.stop()
    current = { userId, engine, runner: new ImportRunner({ engine }) }
  }
  return current.runner
}
