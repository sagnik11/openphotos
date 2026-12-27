/**
 * Loads the timeline index for a filter and keeps it current (OP-034).
 *
 *  - `load()` posts the filter to `POST /api/timeline/index` with the last ETag in `If-None-Match`; a 304 keeps the
 *    index in memory (a browser never caches a POST, so the loader keeps the payload and the tag itself).
 *  - Live: `/api/events` says that something changed; the loader then reads `GET /api/changes` from the index's
 *    sync token. A few single-asset changes become patches (insert, remove, update) of the index and of the layout;
 *    more than `bulkThreshold`, a `reset` event, a change to the album being shown, or a filter the feed cannot be
 *    matched against, refetch the index instead (a 304 if nothing in it changed).
 *    The stream begins with the library's current number (`hello`): an index that has it is not checked again.
 *  - `fetchRows(ids)` gets full rows (`POST /api/assets/rows`, 500 at a time) for the items near the viewport.
 *
 * Listeners get `{ type: 'reset', index }` when the whole index was replaced and `{ type: 'patch', ops }` after edits
 * that were already applied to `index`; pass the ops to `TimelineLayoutClient.patch` in the same order.
 */
import { emitApiEvent, errorFromResponse, getJson, postJson, serverHeaders, ApiError } from '../api/http'
import type { AssetRow, Changes } from '../store/api'
import { keyFromIso, MEDIA_TYPE } from './format'
import { entryFromRow, TimelineIndexStore } from './indexStore'
import type { PatchOp } from './layout'
import type { ServerFilter, SortKey } from '../filters/model'

/**
 * The list a loader holds: the page's scope (favorites, an album), the search text, the filter bar's fields (the
 * shared filter of server/README.md, "Filters and facets") and the order.
 */
export type TimelineFilter = Omit<ServerFilter, 'takenFrom' | 'takenTo'> & {
  favorite?: boolean
  albumId?: string | null
  /** File-name search, case-insensitive. */
  q?: string | null
  includeRawPairs?: boolean
  kind?: 'photo' | 'video' | null
  /** On the capture wall clock, `YYYY-MM-DD` or `YYYY-MM-DDTHH:MM:SS`: from inclusive, to exclusive. */
  takenFrom?: string | null
  takenTo?: string | null
  sort?: SortKey
}

/** What the index's `keys` column holds: the capture wall clock, or for `uploaded-*` the upload time (UTC). */
export type IndexKeyKind = 'taken' | 'uploaded'

export type LoaderEvent = { type: 'reset'; index: TimelineIndexStore } | { type: 'patch'; ops: PatchOp[] }

/** Opens the live stream. `onAlbum` gets the id of a shared album that changed (the `album` event). */
export type TimelineEventsConnector = (handlers: {
  /** `seq`: the library's number, when the stream only says where it stands. */
  onChange: (seq?: number) => void
  onAlbum: (albumId: string) => void
  onReset: () => void
}) => () => void

export const eventSourceTimelineEvents: TimelineEventsConnector = ({ onChange, onAlbum, onReset }) => {
  if (typeof EventSource === 'undefined') return () => {}
  const source = new EventSource('/api/events')
  source.addEventListener('change', () => onChange())
  source.addEventListener('hello', () => onChange())
  source.addEventListener('reset', () => onReset())
  source.addEventListener('shared-reset', () => onReset())
  source.addEventListener('others', () => onReset())
  source.addEventListener('album', (event) => {
    try {
      const data = JSON.parse((event as MessageEvent<string>).data) as { album?: unknown }
      if (typeof data.album === 'string') onAlbum(data.album)
    } catch {
      onReset()
    }
  })
  return () => source.close()
}

export type IndexLoaderOptions = {
  filter: TimelineFilter
  fetchImpl?: typeof fetch
  /** `GET /api/changes?since=`; a test seam. */
  changes?: (since: string) => Promise<Changes>
  /** Null: no live updates (call `sync()` yourself). */
  events?: TimelineEventsConnector | null
  /**
   * The first index is about to be fetched: the time to ask for the first rows too, instead of after it. May return
   * the answer for the index if it was asked for earlier; when that fails, the index is fetched as usual.
   */
  onFirstLoad?: (filter: TimelineFilter) => Promise<IndexAnswer> | null
  /** More changed assets than this in one sync: refetch instead of patching. */
  bulkThreshold?: number
  /** Coalesces bursts of events into one sync. */
  syncDelayMs?: number
}

export const MAX_ROW_IDS = 500

export type IndexAnswer = { status: 304 } | { status: 200; buffer: ArrayBuffer; etag: string | null; keyKind: IndexKeyKind }

/** One request to `POST /api/timeline/index`. Throws `ApiError` like the rest of the client. */
export async function fetchIndex(
  filter: TimelineFilter,
  etag: string | null,
  options: { fetchImpl?: typeof fetch; signal?: AbortSignal; /** As in `apiRequest`. */ emit?: boolean } = {},
): Promise<IndexAnswer> {
  const extra: Record<string, string> = { 'Content-Type': 'application/json', Accept: MEDIA_TYPE }
  if (etag) extra['If-None-Match'] = etag
  const doFetch = options.fetchImpl ?? ((...args: Parameters<typeof fetch>) => fetch(...args))
  let response: Response
  try {
    response = await doFetch('/api/timeline/index', {
      method: 'POST',
      headers: serverHeaders('POST', extra),
      body: JSON.stringify(bodyOf(filter)),
      credentials: 'same-origin',
      signal: options.signal,
    })
  } catch (error) {
    if (options.signal?.aborted) throw error
    throw new ApiError({ status: 0 })
  }
  if (response.status === 304) return { status: 304 }
  if (!response.ok) {
    const text = await response.text().catch(() => '')
    let body: unknown = null
    try {
      body = text ? JSON.parse(text) : null
    } catch {
      body = null
    }
    const error = errorFromResponse(response.status, body, response.headers.get('Retry-After'))
    if (options.emit !== false) {
      if (response.status === 401) emitApiEvent('unauthenticated')
      else if (response.status === 409 && error.code === 'setup_incomplete') emitApiEvent('setup-incomplete')
    }
    throw error
  }
  const keyKind = response.headers.get('X-OpenPhotos-Index-Key') === 'uploaded' ? 'uploaded' : 'taken'
  return { status: 200, buffer: await response.arrayBuffer(), etag: response.headers.get('ETag'), keyKind }
}

const LIST_FIELDS = ['years', 'months', 'kinds', 'cameraMakes', 'cameraModels', 'lenses', 'placeIds', 'fileTypes', 'orientations', 'uploadedBy', 'albumIds', 'personIds', 'tagIds'] as const

/**
 * The filter as a request body: only the fields that are set (the server refuses unknown ones). The index takes the
 * sort too; `POST /api/facets` takes the same body without it.
 */
export function filterBody(filter: TimelineFilter, { sort = true } = {}): Record<string, unknown> {
  const body: Record<string, unknown> = {}
  if (filter.favorite) body.favorite = true
  if (filter.albumId) body.albumId = filter.albumId
  if (filter.q?.trim()) body.q = filter.q.trim()
  if (filter.includeRawPairs) body.includeRawPairs = true
  if (filter.kind) body.kind = filter.kind
  if (filter.takenFrom) body.takenFrom = filter.takenFrom
  if (filter.takenTo) body.takenTo = filter.takenTo
  if (filter.onThisDay) body.onThisDay = filter.onThisDay
  if (typeof filter.hasLocation === 'boolean') body.hasLocation = filter.hasLocation
  for (const field of LIST_FIELDS) {
    const values = filter[field]
    if (values?.length) body[field] = values
  }
  if (filter.personIds?.length && filter.peopleMatch === 'all') body.peopleMatch = 'all'
  if (filter.tagIds?.length && filter.tagsMatch === 'all') body.tagsMatch = 'all'
  if (sort && filter.sort && filter.sort !== 'taken-desc') body.sort = filter.sort
  return body
}

const bodyOf = (filter: TimelineFilter) => filterBody(filter)

/** Full rows for ids (any number; sent 500 at a time). `missing` ids are gone or not readable. */
export async function fetchRows(ids: readonly string[]): Promise<{ items: AssetRow[]; missing: string[] }> {
  const items: AssetRow[] = []
  const missing: string[] = []
  for (let at = 0; at < ids.length; at += MAX_ROW_IDS) {
    const answer = await postJson<{ items: AssetRow[]; missing: string[] }>('/api/assets/rows', {
      ids: ids.slice(at, at + MAX_ROW_IDS),
    })
    items.push(...answer.items)
    missing.push(...answer.missing)
  }
  return { items, missing }
}

export class TimelineIndexLoader {
  index: TimelineIndexStore | null = null
  etag: string | null = null
  /** What the keys of the index are (the `X-OpenPhotos-Index-Key` header of its last 200). */
  keyKind: IndexKeyKind = 'taken'
  readonly filter: TimelineFilter
  private listeners = new Set<(event: LoaderEvent) => void>()
  private readonly fetchImpl: typeof fetch | undefined
  private readonly changes: (since: string) => Promise<Changes>
  private readonly events: TimelineEventsConnector | null
  private readonly onFirstLoad: IndexLoaderOptions['onFirstLoad']
  /** What the stream said before the first index was here: a number, or -1 for a change. */
  private heard: number | null = null
  private readonly bulkThreshold: number
  private readonly syncDelayMs: number
  private closeEvents: (() => void) | null = null
  private timer: ReturnType<typeof setTimeout> | undefined
  private running: Promise<void> | null = null
  private again: 'sync' | 'refetch' | null = null
  private disposed = false
  private loading: Promise<TimelineIndexStore> | null = null
  private readonly bounds: { from: number; to: number }

  constructor(options: IndexLoaderOptions) {
    this.filter = { ...options.filter }
    this.fetchImpl = options.fetchImpl
    this.changes = options.changes ?? ((since) => getJson<Changes>(`/api/changes?since=${encodeURIComponent(since)}`))
    this.events = options.events === undefined ? eventSourceTimelineEvents : options.events
    this.onFirstLoad = options.onFirstLoad
    this.bulkThreshold = options.bulkThreshold ?? 50
    this.syncDelayMs = options.syncDelayMs ?? 150
    this.bounds = {
      from: this.filter.takenFrom ? keyFromIso(this.filter.takenFrom) : Number.NEGATIVE_INFINITY,
      to: this.filter.takenTo ? keyFromIso(this.filter.takenTo) : Number.POSITIVE_INFINITY,
    }
  }

  subscribe(listener: (event: LoaderEvent) => void): () => void {
    this.listeners.add(listener)
    return () => void this.listeners.delete(listener)
  }

  protected emit(event: LoaderEvent) {
    if (this.disposed) return
    for (const listener of [...this.listeners]) listener(event)
  }

  /**
   * Fetches the index (304 keeps the one in memory). Emits `reset` when it was replaced. Calls made while a fetch is on
   * its way share it.
   */
  load(): Promise<TimelineIndexStore> {
    this.loading ??= this.fetchNow().finally(() => {
      this.loading = null
    })
    return this.loading
  }

  /** As `load`, for a change that the fetch on its way may have missed. */
  async loadAnew(): Promise<void> {
    await this.loading?.catch(() => {})
    await this.load()
  }

  private async fetchNow(): Promise<TimelineIndexStore> {
    const early = this.index ? null : this.onFirstLoad?.(this.filter)
    const ask = () => fetchIndex(this.filter, this.index ? this.etag : null, { fetchImpl: this.fetchImpl })
    const answer = await (early ? early.catch(ask) : ask())
    if (answer.status === 304 && this.index) return this.index
    if (answer.status === 304) throw new Error('304 without an index') // cannot happen: no tag was sent
    this.index = TimelineIndexStore.fromPayload(answer.buffer)
    this.etag = answer.etag
    this.keyKind = answer.keyKind
    const heard = this.heard
    this.heard = null
    if (heard !== null && heard !== this.index.syncToken) this.schedule('sync')
    this.emit({ type: 'reset', index: this.index })
    return this.index
  }

  /**
   * Takes items out at once (the user trashed them, or took them out of the album shown), before the change feed says
   * so; the feed's removal later finds nothing to do. Emits one `patch`.
   */
  removeIds(ids: Iterable<string>) {
    const index = this.index
    if (!index) return
    const ops: PatchOp[] = []
    const wanted = new Set(ids)
    if (wanted.size <= 32) {
      for (const id of wanted) {
        const position = index.indexOf(id)
        if (position < 0) continue
        index.removeAt(position)
        ops.push({ type: 'remove', position })
      }
    } else {
      // Many (a whole selection): one pass over the index.
      for (const position of index.removeIds(wanted)) ops.push({ type: 'remove', position })
    }
    if (ops.length) this.emit({ type: 'patch', ops })
  }

  /**
   * Moves items in front of `beforeId` (null: to the end) at once, for a move in album order; the server's answer is
   * fetched later. The tag is dropped, so a refused move is undone by the next load. Emits one `patch`.
   */
  moveIds(ids: readonly string[], beforeId: string | null) {
    const index = this.index
    if (!index) return
    const wanted = new Set(ids)
    const positions = [...wanted].map((id) => index.indexOf(id)).filter((at) => at >= 0)
    const entries = positions.sort((a, b) => a - b).map((at) => index.entryAt(at))
    if (!entries.length || (beforeId !== null && (wanted.has(beforeId) || index.indexOf(beforeId) < 0))) return
    const ops: PatchOp[] = []
    for (const position of index.removeIds(wanted)) ops.push({ type: 'remove', position })
    let at = beforeId === null ? index.count : index.indexOf(beforeId)
    for (const entry of entries) {
      index.insert(at, entry)
      ops.push({ type: 'insert', position: at, key: entry.key, aspect: entry.aspect, traits: index.traitsAt(at) })
      at++
    }
    this.etag = null
    this.emit({ type: 'patch', ops })
  }

  /** Whether the list holds the members of this album. */
  private ofAlbum(albumId: string): boolean {
    return this.filter.albumId === albumId || !!this.filter.albumIds?.includes(albumId)
  }

  /** Opens the live stream; events schedule a sync (or a refetch). */
  start() {
    this.disposed = false
    if (!this.events) return
    this.closeEvents = this.events({
      onChange: (seq) => {
        if (!this.index) this.heard = this.heard === null && seq !== undefined ? seq : -1
        else if (seq !== this.index.syncToken) this.schedule('sync')
      },
      onAlbum: (albumId) => {
        if (this.ofAlbum(albumId)) this.schedule('refetch')
      },
      onReset: () => this.schedule('refetch'),
    })
  }

  dispose() {
    this.disposed = true
    clearTimeout(this.timer)
    this.closeEvents?.()
    this.closeEvents = null
  }

  /** Coalesces events; a refetch wins over a sync. */
  schedule(kind: 'sync' | 'refetch') {
    if (this.again !== 'refetch') this.again = kind
    if (this.running) return
    clearTimeout(this.timer)
    this.timer = setTimeout(() => void this.drain(), this.syncDelayMs)
  }

  private async drain() {
    while (this.again && !this.disposed) {
      const kind = this.again
      this.again = null
      this.running = kind === 'refetch' ? this.load().then(() => undefined) : this.sync()
      try {
        await this.running
      } catch {
        // Offline or a server error: the next event (or `sync()` call) tries again.
      } finally {
        this.running = null
      }
    }
  }

  /** Reads the change feed from the index's token and patches the index, or refetches it. */
  async sync(): Promise<void> {
    const index = this.index
    if (!index) return
    let since = String(index.syncToken)
    const assets = new Map<string, AssetRow>()
    const removed = new Set<string>()
    let albumTouched = false
    for (let page = 0; ; page++) {
      let changes: Changes
      try {
        changes = await this.changes(since)
      } catch (error) {
        if (error instanceof ApiError && error.status === 410) return void (await this.load())
        throw error
      }
      for (const row of changes.assets) {
        assets.set(row.id, row)
        removed.delete(row.id)
      }
      for (const id of changes.removedAssets) {
        assets.delete(id)
        removed.add(id)
      }
      if (changes.albums.some((a) => this.ofAlbum(a.id)) || changes.removedAlbums.some((id) => this.ofAlbum(id))) albumTouched = true
      since = changes.next
      if (!changes.more) break
      if (page >= 3 || assets.size + removed.size > this.bulkThreshold) return void (await this.load())
    }
    if (this.index !== index) return // replaced meanwhile
    if (
      albumTouched ||
      this.filter.includeRawPairs || // the feed reports a hidden RAW as removed, which this list still shows
      assets.size + removed.size > this.bulkThreshold ||
      (assets.size > 0 && !this.patchable) // a changed row whose place or membership a row cannot tell
    ) {
      await this.load()
      return
    }
    const ops = this.apply(index, assets, removed)
    index.syncToken = Number(since)
    if (ops.length) this.emit({ type: 'patch', ops })
  }

  /**
   * Whether a changed row can be patched into this list: the order is the index's own (capture time, newest first)
   * and every field of the filter can be checked against a row. Otherwise a changed row refetches the index (a 304
   * when nothing in it changed); removals are patched either way.
   */
  get patchable(): boolean {
    const f = this.filter
    if (f.sort && f.sort !== 'taken-desc') return false
    if (f.kinds?.some((k) => k !== 'photo' && k !== 'video')) return false
    return !(
      f.cameraMakes?.length ||
      f.cameraModels?.length ||
      f.lenses?.length ||
      f.placeIds?.length ||
      f.personIds?.length ||
      f.tagIds?.length ||
      f.q?.trim() || // also the name of a tag
      typeof f.hasLocation === 'boolean' ||
      f.orientations?.length ||
      f.uploadedBy?.length ||
      f.albumIds?.length
    )
  }

  private matches(row: AssetRow): boolean {
    const f = this.filter
    if (f.favorite && !row.favorite) return false
    if (f.kind && row.kind !== f.kind) return false
    if (f.kinds?.length && !(f.kinds as readonly string[]).includes(row.kind)) return false
    if (f.fileTypes?.length && !f.fileTypes.includes(row.mime.toLowerCase())) return false
    // Years and months OR together; the range and On this day AND with them (all on the capture wall clock).
    const local = row.sortKey
    const dated = !!(f.years?.length || f.months?.length)
    if (dated && !(f.years?.includes(Number(local.slice(0, 4))) || f.months?.includes(local.slice(0, 7)))) return false
    if (f.onThisDay && local.slice(5, 10) !== f.onThisDay) return false
    const key = keyFromIso(row.sortKey)
    return key >= this.bounds.from && key < this.bounds.to
  }

  private apply(index: TimelineIndexStore, assets: Map<string, AssetRow>, removed: Set<string>): PatchOp[] {
    const ops: PatchOp[] = []
    const remove = (position: number) => {
      index.removeAt(position)
      ops.push({ type: 'remove', position })
    }
    for (const id of removed) {
      const position = index.indexOf(id)
      if (position >= 0) remove(position)
    }
    for (const row of assets.values()) {
      const position = index.indexOf(row.id)
      if (!this.matches(row)) {
        if (position >= 0) remove(position)
        continue
      }
      const entry = entryFromRow(row)
      if (position >= 0) {
        const prev = index.entryAt(position)
        // Same place in the order: an update in place. Otherwise it moves (its date was changed).
        const target = index.insertPosition(entry.key, entry.id)
        if (entry.key === prev.key || target === position || target === position + 1) {
          index.set(position, entry)
          ops.push({ type: 'update', position, key: entry.key, aspect: entry.aspect, traits: index.traitsAt(position) })
          continue
        }
        remove(position)
      } else if (this.filter.albumId) {
        continue // membership is not in the row: an album change refetches instead
      }
      const at = index.insertPosition(entry.key, entry.id)
      index.insert(at, entry)
      ops.push({ type: 'insert', position: at, key: entry.key, aspect: entry.aspect, traits: index.traitsAt(at) })
    }
    return ops
  }
}
