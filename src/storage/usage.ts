/**
 * The storage meter (OP-031): `GET /api/storage/usage`. One small store per signed-in session, shared by the sidebar
 * line, the account page and the admin page. It never polls: it loads when a screen first asks, again when the tab
 * comes back into focus (at most every `FOCUS_MIN_MS`), and shortly after something changed the bytes (an upload
 * finished, photos were trashed, restored or purged: `invalidate`, coalesced over `INVALIDATE_MS`).
 */
import { getJson } from '../api/http'

export type UsagePart = {
  originalBytes: number
  derivativeBytes: number
  totalBytes: number
  photos: number
  videos: number
  trashItems: number
  trashBytes: number
  objects: number
}

export type Usage = {
  library: UsagePart
  /** Every library on the server; owners and admins only, else null. */
  server: (UsagePart & { libraries: number }) | null
}

export type UsageState = { usage: Usage | null; loading: boolean; error: boolean }

export const FOCUS_MIN_MS = 30_000
export const INVALIDATE_MS = 1500

export const fetchUsage = () => getJson<Usage>('/api/storage/usage')

export class UsageStore {
  private state: UsageState = { usage: null, loading: false, error: false }
  private listeners = new Set<() => void>()
  private loadedAt = 0
  private timer: ReturnType<typeof setTimeout> | undefined
  private inFlight = false
  private again = false
  private readonly fetcher: () => Promise<Usage>

  constructor(fetcher: () => Promise<Usage> = fetchUsage) {
    this.fetcher = fetcher
  }

  subscribe = (listener: () => void) => {
    this.listeners.add(listener)
    return () => void this.listeners.delete(listener)
  }

  getSnapshot = () => this.state

  private set(next: Partial<UsageState>) {
    this.state = { ...this.state, ...next }
    for (const listener of [...this.listeners]) listener()
  }

  /** Loads once: a screen that needs the numbers calls this when it appears. Does nothing once they are there. */
  ensure() {
    if (this.state.usage === null && !this.inFlight) void this.load()
  }

  /** Loads again unless the numbers are younger than `minAgeMs` (the tab came back into focus). */
  refresh(minAgeMs = 0) {
    if (this.state.usage === null && !this.state.error) return
    if (Date.now() - this.loadedAt < minAgeMs) return
    void this.load()
  }

  /** Something changed the bytes: refresh soon, once for a burst of changes. Only once the numbers were asked for. */
  invalidate() {
    if (this.state.usage === null && !this.state.error && !this.inFlight) return
    clearTimeout(this.timer)
    this.timer = setTimeout(() => void this.load(), INVALIDATE_MS)
  }

  /** Cancels a refresh that is waiting. */
  cancel() {
    clearTimeout(this.timer)
  }

  private async load() {
    if (this.inFlight) {
      this.again = true
      return
    }
    this.inFlight = true
    this.set({ loading: true })
    try {
      const usage = await this.fetcher()
      this.loadedAt = Date.now()
      this.set({ usage, loading: false, error: false })
    } catch {
      // Keep the last numbers when a refresh fails; say so only when there are none.
      this.set({ loading: false, error: this.state.usage === null })
    } finally {
      this.inFlight = false
      if (this.again) {
        this.again = false
        void this.load()
      }
    }
  }
}
