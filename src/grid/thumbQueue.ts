/**
 * Thumbnail loading for the server grid (OP-030): progressive, in viewport order, never all at once.
 *
 *  - A tile asks for its thumbnail only once it is within about a screen of the viewport (`want`), with its
 *    position on the page as the rank. Pending tiles start top to bottom, then left to right.
 *  - At most `maxInFlight` thumbnails load at once (HTTP/2 multiplexes, but a short queue keeps the first
 *    screen first). A tile that leaves the margin before its image arrived is dropped (`cancel`): it clears its
 *    `src`, which cancels the request, and frees its slot.
 *  - While the page scrolls fast (more than `fastScreensPerSecond`), nothing new starts; loading resumes
 *    `resumeDelayMs` after the scrolling slows, by which time tiles that were scrolled past have left.
 *    Wheel input counts too: someone wheeling hard against the end of what is loaded is about to move on
 *    as soon as the next page arrives, so the tiles at the old end are not worth starting.
 *
 * Framework-free and clock-injectable, so the rules are unit-tested (thumbQueue.test.ts).
 */

export type Rank = { top: number; left: number }

type Pending = { id: string; rank: Rank; start: () => void; near: () => boolean }

export type ThumbQueueOptions = {
  maxInFlight?: number
  fastScreensPerSecond?: number
  resumeDelayMs?: number
  now?: () => number
  setTimer?: (fn: () => void, ms: number) => unknown
  clearTimer?: (handle: unknown) => void
  /** Runs `fn` at the next frame (requestAnimationFrame); tests pass an immediate one. */
  afterFrame?: (fn: () => void) => void
}

const byRank = (a: Pending, b: Pending) => a.rank.top - b.rank.top || a.rank.left - b.rank.left

export class ThumbQueue {
  readonly maxInFlight: number
  private readonly fast: number
  private readonly resumeDelayMs: number
  private readonly now: () => number
  private readonly setTimer: (fn: () => void, ms: number) => unknown
  private readonly clearTimer: (handle: unknown) => void
  private readonly afterFrame: (fn: () => void) => void
  private lastFast = -Infinity
  private resumeGeneration = 0
  private pending = new Map<string, Pending>()
  private inFlight = new Set<string>()
  private loaded = new Set<string>()
  private paused = false
  private resumeTimer: unknown = null
  private lastScroll: { y: number; t: number } | null = null
  private lastWheel: number | null = null

  constructor(options: ThumbQueueOptions = {}) {
    this.maxInFlight = options.maxInFlight ?? 6
    this.fast = options.fastScreensPerSecond ?? 2
    this.resumeDelayMs = options.resumeDelayMs ?? 120
    this.now = options.now ?? (() => performance.now())
    this.setTimer = options.setTimer ?? ((fn, ms) => setTimeout(fn, ms))
    this.clearTimer = options.clearTimer ?? ((handle) => clearTimeout(handle as ReturnType<typeof setTimeout>))
    this.afterFrame =
      options.afterFrame ?? ((fn) => (typeof requestAnimationFrame === 'function' ? requestAnimationFrame(() => fn()) : fn()))
  }

  /**
   * The tile is near the viewport: `start` is called when its turn comes (at once if it was loaded before).
   * `near` is asked again just before starting: the observer's "left the margin" can arrive late during a fast
   * scroll, and a tile that is no longer near is dropped instead of started.
   */
  want(id: string, rank: Rank, start: () => void, near: () => boolean = () => true) {
    if (this.loaded.has(id)) return start() // in the browser cache: no slot needed
    if (this.inFlight.has(id)) return
    this.pending.set(id, { id, rank, start, near })
    this.pump()
  }

  /** The tile left the margin before its image arrived. */
  cancel(id: string) {
    this.pending.delete(id)
    if (this.inFlight.delete(id)) this.pump()
  }

  /** The image loaded (or failed: `ok` false, so it is tried again next time). */
  done(id: string, ok = true) {
    this.pending.delete(id)
    if (ok) this.loaded.add(id)
    if (this.inFlight.delete(id)) this.pump()
  }

  /** Feed scroll positions (pixels) with the viewport height; fast scrolling pauses new loads. */
  scrolled(y: number, viewportHeight: number) {
    const t = this.now()
    const last = this.lastScroll
    this.lastScroll = { y, t }
    if (!last || viewportHeight <= 0) return
    const dt = Math.max(1, t - last.t)
    this.speed((Math.abs(y - last.y) / viewportHeight) * (1000 / dt))
  }

  /** Feed wheel deltas (pixels): fast wheeling pauses new loads even where the page cannot move. */
  wheeled(deltaY: number, viewportHeight: number) {
    const t = this.now()
    const last = this.lastWheel
    this.lastWheel = t
    if (last === null || viewportHeight <= 0) return
    // A wheel event comes every frame or so while the wheel turns; a lone notch after a pause is slow.
    const dt = Math.max(16, t - last)
    this.speed((Math.abs(deltaY) / viewportHeight) * (1000 / dt))
  }

  private speed(screensPerSecond: number) {
    if (screensPerSecond <= this.fast) return
    this.lastFast = this.now()
    this.paused = true
    this.armResume(this.resumeDelayMs)
  }

  private armResume(ms: number) {
    if (this.resumeTimer !== null) this.clearTimer(this.resumeTimer)
    const generation = ++this.resumeGeneration
    this.resumeTimer = this.setTimer(() => {
      this.resumeTimer = null
      // A long task (a page of tiles rendering) can make the timer late while input waits behind it. That
      // input is handled before the next frame, so look again then: a fling still going keeps the pause.
      this.afterFrame(() => {
        if (generation !== this.resumeGeneration || !this.paused) return
        const quiet = this.now() - this.lastFast
        if (quiet < this.resumeDelayMs) return this.armResume(this.resumeDelayMs - quiet)
        this.paused = false
        this.pump()
      })
    }, ms)
  }

  /** Every thumbnail near the viewport is there (or failed). */
  get isIdle() {
    return this.pending.size === 0 && this.inFlight.size === 0
  }

  get isPaused() {
    return this.paused
  }

  /** For tests and diagnostics. */
  stats() {
    return { pending: this.pending.size, inFlight: this.inFlight.size, loaded: this.loaded.size }
  }

  private pump() {
    if (this.paused) return
    while (this.inFlight.size < this.maxInFlight && this.pending.size > 0) {
      const next = [...this.pending.values()].sort(byRank)[0]!
      this.pending.delete(next.id)
      if (!next.near()) continue
      this.inFlight.add(next.id)
      next.start()
    }
  }

  dispose() {
    this.resumeGeneration++
    if (this.resumeTimer !== null) this.clearTimer(this.resumeTimer)
    this.pending.clear()
    this.inFlight.clear()
  }
}
