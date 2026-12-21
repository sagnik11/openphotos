import { isApiError } from '../api/http'

/**
 * Adding uploaded files to an album ("Upload to this album"). As each file of an album upload finishes, its asset
 * id (or, for a duplicate, the id of the asset already in the library) is queued here; the queue goes to the
 * server in chunks with `POST /api/albums/{id}/assets`, a moment after the last file or as soon as a chunk is full,
 * so a 500-file upload makes a handful of requests. The queue is kept in localStorage, so adds that were pending
 * when the page closed are sent on the next start. It lives beside the upload engine, not in a page, so leaving the
 * album does not stop it.
 *
 * Failures: a network error, a 5xx, a 429 or a 401 waits and tries again (with back-off). A 403 (`read_only`,
 * `owner_only`: the user is no longer a contributor) or a 404 for the album itself drops that album's queue and
 * says so. A 404 for a chunk of an album that is still there means one of the assets is gone (deleted, trashed):
 * the chunk is halved until the culprit is found and skipped.
 */

export const ALBUM_ADD_CHUNK = 200
const STORAGE_PREFIX = 'openphotos.albumAdds.'

export type AlbumAddDrop = 'gone' | 'readOnly'

export type AlbumAddDeps = {
  /** `POST /api/albums/{id}/assets`; resolves to the count added. */
  send(albumId: string, assetIds: string[]): Promise<number>
  /** Whether the album can still be read (`GET /api/albums/{id}` is not 404). */
  albumExists(albumId: string): Promise<boolean>
  /** After a chunk went in: refresh the album. */
  onAdded(albumId: string, count: number): void
  /** The album's queue was dropped: it is gone, or the user may no longer add to it. */
  onDropped(albumId: string, reason: AlbumAddDrop, count: number): void
  /** Where the queue survives a reload; null keeps it in memory only. */
  storage?: Pick<Storage, 'getItem' | 'setItem' | 'removeItem'> | null
  /** Per user, so two accounts on one browser keep their own queues. */
  userId: string
  chunk?: number
  /** Wait this long after the last queued id before sending. */
  delayMs?: number
  retryBaseMs?: number
  retryMaxMs?: number
}

type Outcome = 'ok' | 'retry' | AlbumAddDrop

export class AlbumAdds {
  private readonly deps: AlbumAddDeps
  private readonly chunk: number
  private readonly delayMs: number
  private readonly pending = new Map<string, string[]>()
  private readonly listeners = new Set<() => void>()
  private timer: ReturnType<typeof setTimeout> | null = null
  private running = false
  private failures = 0
  private retryAfterMs: number | undefined
  private disposed = false

  constructor(deps: AlbumAddDeps) {
    this.deps = deps
    this.chunk = deps.chunk ?? ALBUM_ADD_CHUNK
    this.delayMs = deps.delayMs ?? 600
    this.load()
    if (this.pending.size > 0) this.schedule(0)
  }

  private get key() {
    return STORAGE_PREFIX + this.deps.userId
  }

  private load() {
    try {
      const raw = this.deps.storage?.getItem(this.key)
      if (!raw) return
      const data = JSON.parse(raw) as Record<string, unknown>
      for (const [albumId, ids] of Object.entries(data)) {
        if (Array.isArray(ids)) {
          const valid = ids.filter((id): id is string => typeof id === 'string')
          if (valid.length) this.pending.set(albumId, valid)
        }
      }
    } catch {
      // A broken entry is dropped; the photos are still in the library.
    }
  }

  private save() {
    try {
      if (this.pending.size === 0) this.deps.storage?.removeItem(this.key)
      else this.deps.storage?.setItem(this.key, JSON.stringify(Object.fromEntries(this.pending)))
    } catch {
      // Storage full or refused: the queue still works for this page.
    }
  }

  subscribe = (listener: () => void) => {
    this.listeners.add(listener)
    return () => void this.listeners.delete(listener)
  }

  private emit() {
    for (const listener of [...this.listeners]) listener()
  }

  /** Asset ids waiting to go into any album. */
  pendingTotal(): number {
    let n = 0
    for (const ids of this.pending.values()) n += ids.length
    return n
  }

  /** Asset ids waiting to go into the album. */
  pendingFor(albumId: string): number {
    return this.pending.get(albumId)?.length ?? 0
  }

  enqueue(albumId: string, assetId: string) {
    if (this.disposed) return
    const ids = this.pending.get(albumId) ?? []
    if (!ids.includes(assetId)) ids.push(assetId)
    this.pending.set(albumId, ids)
    this.save()
    this.emit()
    // A full chunk goes now; otherwise wait a moment for the files finishing next to it.
    if (!this.running) this.schedule(ids.length >= this.chunk ? 0 : this.delayMs)
  }

  private schedule(ms: number) {
    if (this.disposed) return
    if (this.timer) clearTimeout(this.timer)
    this.timer = setTimeout(() => {
      this.timer = null
      void this.flush()
    }, ms)
  }

  /** Sends everything queued, chunk by chunk. Resolves when the queue is empty or waiting to retry. */
  async flush(): Promise<void> {
    if (this.running || this.disposed) return
    this.running = true
    try {
      while (!this.disposed) {
        const next = this.pending.entries().next()
        if (next.done) break
        const [albumId, ids] = next.value
        const chunk = ids.slice(0, this.chunk)
        const outcome = await this.sendChunk(albumId, chunk)
        if (this.disposed) return
        if (outcome === 'retry') {
          this.failures++
          const backoff = Math.min(this.deps.retryMaxMs ?? 60_000, (this.deps.retryBaseMs ?? 2_000) * 2 ** (this.failures - 1))
          this.schedule(Math.max(backoff, this.retryAfterMs ?? 0))
          this.retryAfterMs = undefined
          return
        }
        this.failures = 0
        if (outcome === 'ok') {
          this.remove(albumId, chunk)
        } else {
          const count = this.pendingFor(albumId)
          this.pending.delete(albumId)
          this.save()
          this.emit()
          this.deps.onDropped(albumId, outcome, count)
        }
      }
    } finally {
      this.running = false
    }
    // Ids queued while the last request was in flight.
    if (this.pending.size > 0 && !this.timer && !this.disposed) this.schedule(this.delayMs)
  }

  private remove(albumId: string, sent: string[]) {
    const done = new Set(sent)
    const left = (this.pending.get(albumId) ?? []).filter((id) => !done.has(id))
    if (left.length) this.pending.set(albumId, left)
    else this.pending.delete(albumId)
    this.save()
    this.emit()
  }

  private async sendChunk(albumId: string, ids: string[]): Promise<Outcome> {
    try {
      const count = await this.deps.send(albumId, ids)
      this.deps.onAdded(albumId, count)
      return 'ok'
    } catch (error) {
      const status = isApiError(error) ? error.status : 0
      if (status === 403) return 'readOnly'
      if (status === 404) {
        let exists: boolean
        try {
          exists = await this.deps.albumExists(albumId)
        } catch {
          return 'retry'
        }
        if (!exists) return 'gone'
        // One of these assets is no longer in the library: find it by halves and skip it.
        if (ids.length === 1) return 'ok'
        const half = Math.ceil(ids.length / 2)
        for (const part of [ids.slice(0, half), ids.slice(half)]) {
          const outcome = await this.sendChunk(albumId, part)
          if (outcome !== 'ok') return outcome
          this.remove(albumId, part)
        }
        return 'ok'
      }
      if (status === 400 || status === 422) return 'ok' // malformed ids: nothing to retry
      if (isApiError(error)) this.retryAfterMs = error.retryAfterMs
      return 'retry'
    }
  }

  dispose() {
    this.disposed = true
    if (this.timer) clearTimeout(this.timer)
    this.timer = null
    this.listeners.clear()
  }
}
