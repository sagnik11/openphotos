/**
 * Fetches deep-zoom tiles for the viewer (OP-039) with a bounded number of requests in flight.
 *
 * `want(list)` says which tiles are on screen now, most important first. Tiles no longer wanted are dropped from the
 * queue and their requests aborted (a fast pan or a zoom to another level never leaves a backlog); wanted ones not
 * yet cached are fetched, at most `concurrency` at a time. Decoded tiles are kept in a small LRU cache and released
 * (`dispose`, e.g. `ImageBitmap.close`) when evicted. A tile that fails is not asked for again until `retry`.
 */
export type TileRequest = { key: string; url: string }

/** The tiles wanted now: all here, some on their way, or some that did not load (and none on their way). */
export type TilesState = 'ready' | 'loading' | 'failed'

export type LoaderOptions<T> = {
  load: (url: string, signal: AbortSignal) => Promise<T>
  dispose?: (tile: T) => void
  /** Called after a tile is decoded and cached (the stage redraws). */
  onLoad?: (key: string) => void
  /** Called when what is wanted starts, arrives or fails, with where it stands. */
  onState?: (state: TilesState) => void
  concurrency?: number
  cacheSize?: number
}

export const TILE_CONCURRENCY = 6
export const TILE_CACHE = 160

export class TileLoader<T> {
  private readonly opts: Required<Omit<LoaderOptions<T>, 'dispose' | 'onLoad' | 'onState'>> & Pick<LoaderOptions<T>, 'dispose' | 'onLoad' | 'onState'>
  private readonly cache = new Map<string, T>()
  private readonly inflight = new Map<string, AbortController>()
  private readonly failed = new Set<string>()
  private queue: TileRequest[] = []
  private wanted: readonly TileRequest[] = []
  private destroyed = false
  /** For tests and the request-pattern check: what was asked of the network. */
  readonly stats = { started: 0, aborted: 0, loaded: 0, failed: 0, maxInflight: 0 }

  constructor(options: LoaderOptions<T>) {
    this.opts = { concurrency: TILE_CONCURRENCY, cacheSize: TILE_CACHE, ...options }
  }

  /** The tiles to show now, most important first; replaces the previous list. */
  want(requests: readonly TileRequest[]) {
    if (this.destroyed) return
    this.wanted = requests
    const wanted = new Set(requests.map((r) => r.key))
    for (const [key, controller] of this.inflight) {
      if (wanted.has(key)) continue
      controller.abort()
      this.inflight.delete(key)
      this.stats.aborted++
    }
    this.queue = requests.filter((r) => !this.cache.has(r.key) && !this.inflight.has(r.key) && !this.failed.has(r.key))
    this.pump()
  }

  get state(): TilesState {
    if (this.inflight.size > 0 || this.queue.length > 0) return 'loading'
    return this.wanted.some((r) => this.failed.has(r.key)) ? 'failed' : 'ready'
  }

  /** Asks again for the wanted tiles that failed. */
  retry() {
    this.failed.clear()
    this.want(this.wanted)
  }

  /** A cached tile (and marks it recently used). */
  get(key: string): T | undefined {
    const tile = this.cache.get(key)
    if (tile !== undefined) {
      this.cache.delete(key)
      this.cache.set(key, tile)
    }
    return tile
  }

  has(key: string) {
    return this.cache.has(key)
  }

  get inFlight() {
    return this.inflight.size
  }

  destroy() {
    this.destroyed = true
    this.queue = []
    for (const controller of this.inflight.values()) controller.abort()
    this.inflight.clear()
    for (const tile of this.cache.values()) this.opts.dispose?.(tile)
    this.cache.clear()
  }

  private pump() {
    while (!this.destroyed && this.inflight.size < this.opts.concurrency && this.queue.length > 0) {
      const next = this.queue.shift()!
      this.start(next)
    }
    if (!this.destroyed) this.opts.onState?.(this.state)
  }

  private start({ key, url }: TileRequest) {
    const controller = new AbortController()
    this.inflight.set(key, controller)
    this.stats.started++
    this.stats.maxInflight = Math.max(this.stats.maxInflight, this.inflight.size)
    this.opts.load(url, controller.signal).then(
      (tile) => {
        if (this.inflight.get(key) === controller) this.inflight.delete(key)
        if (this.destroyed) {
          this.opts.dispose?.(tile)
          return
        }
        this.stats.loaded++
        this.put(key, tile)
        this.opts.onLoad?.(key)
        this.pump()
      },
      () => {
        if (this.inflight.get(key) === controller) {
          this.inflight.delete(key)
          // An abort is not a failure: the tile may be wanted again later.
          if (!controller.signal.aborted) {
            this.failed.add(key)
            this.stats.failed++
          }
        }
        this.pump()
      },
    )
  }

  private put(key: string, tile: T) {
    const old = this.cache.get(key)
    if (old !== undefined && old !== tile) this.opts.dispose?.(old)
    this.cache.delete(key)
    this.cache.set(key, tile)
    while (this.cache.size > this.opts.cacheSize) {
      const [oldest, value] = this.cache.entries().next().value as [string, T]
      this.cache.delete(oldest)
      this.opts.dispose?.(value)
    }
  }
}

/** Decoded tile: an `ImageBitmap` where the browser has `createImageBitmap`, else an `<img>` from a blob URL. */
export type TileImage = ImageBitmap | HTMLImageElement

/** Fetches a tile same-origin with the session cookie and decodes it off the main thread. */
export async function loadTileImage(url: string, signal: AbortSignal): Promise<TileImage> {
  const response = await fetch(url, { signal, credentials: 'same-origin' })
  if (!response.ok) throw new Error(`tile ${response.status}`)
  const blob = await response.blob()
  if (typeof createImageBitmap === 'function') return createImageBitmap(blob)
  const src = URL.createObjectURL(blob)
  try {
    const img = new Image()
    img.src = src
    await img.decode()
    return img
  } finally {
    URL.revokeObjectURL(src)
  }
}

export const disposeTileImage = (tile: TileImage) => {
  if ('close' in tile) tile.close()
}
