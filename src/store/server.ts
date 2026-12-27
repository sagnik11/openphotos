/**
 * The library on an OpenPhotos server (OP-030), behind the same `LibraryStore` interface as the browser-only one.
 *
 *  - Lists (the timeline, favorites, an album, a search) load in pages of `PAGE_SIZE` with keyset cursors; the grid
 *    asks for the next page when its sentinel comes into view (`loadMore`). Rows are kept once, by id, in memory.
 *  - Sync: the first page's `syncToken` is the store's cursor. `sync()` asks `GET /api/changes?since=` (looping while
 *    `more`) and applies changed rows, tombstones and albums to every loaded list: a new or changed row is placed by
 *    its sort key if it falls inside what is loaded, and dropped from lists it no longer matches.
 *  - Live: `/api/events` (Server-Sent Events) only says that something changed; each event schedules a sync. When the
 *    stream cannot be opened (or EventSource does not exist) the store polls instead. It also syncs when an upload
 *    finishes, when the tab becomes visible and when the network comes back.
 *  - The Trash (view `trash`) is one more list, paged from `GET /api/trash`; its rows carry `trash` (days left). Sync
 *    reloads it when something was removed from the library or came back out of the trash. Restore and purge take
 *    photos out of it at once.
 *  - Shared albums (SHR-5): `GET /api/shared-albums` lists the albums other people shared with the user; their
 *    photos load through the same album lists (`GET /api/assets?album=`). The stream's `album` events (a share made,
 *    changed or revoked, an album renamed, photos added) refetch that list and reload the album's open list;
 *    `shared-reset` refetches everything shared. The owner's streams get `share` events for their own albums, which
 *    bump `shareRevision` so the people list fetches again.
 *  - Shared library: `others` says that the photos other people have in it changed, or whose they are. The change
 *    feed is the user's own, so the lists, the counts and the rows of others that are in memory are asked for again.
 *  - Writes are optimistic: a favorite shows at once and is sent with `If-Match` on the row's revision. A conflict
 *    takes the server's row and says so; any other failure puts the old state back and says so.
 *  - The timeline (OP-035): `timeline(query)` hands out one `TimelineIndexLoader` per list (Photos, Favorites, an
 *    album, a search), kept for the next visit. Loaders share this store's one live stream (they never open their
 *    own) and are told about local edits at once (a trash, a removal from the album, an unfavorite in Favorites).
 *    `loadPhotos(ids)` fetches the rows of the tiles near the viewport (`POST /api/assets/rows`) into the same row
 *    map, with a bound on how many such rows stay in memory.
 */
import { isApiError } from '../api/http'
import type { DateEdit } from '../dates/edit'
import { MAX_IDS, type LocationEdit } from '../locations/api'
import { ResultsLoader } from '../ml/results'
import type { SearchAnswer } from '../ml/types'
import { TimelineIndexLoader, type IndexAnswer, type TimelineEventsConnector, type TimelineFilter } from '../timeline/indexLoader'
import type { EarlyAnswers } from './early'
import { onPeopleChanged } from '../ml/state'
import { onTagsChanged } from '../tags/state'
import type { AlbumSummary, Photo } from '../types'
import { clearDetailCache } from '../viewer/assetDetail'
import { FIRST_ROWS, PAGE_SIZE, type AlbumRow, type AssetRow, type Changes, type LibraryApi, type LibrarySummary, type PageQuery } from './api'
import { albumToSummary, compareRows, rowToPhoto } from './rows'
import type { DateOutcome, LibraryQuery, LibraryStore, ListState, LocationOutcome, MetaState, PhotoState, SharedAlbumsState, StorageState, StoreNotice } from './types'

type Filter = { favorite: boolean; albumId: string | null; q: string; trash: boolean }

type Entry = {
  filter: Filter
  ids: string[]
  cursor: string | null
  hasMore: boolean
  loading: boolean
  error: boolean
  started: boolean
  /** Bumped when the list is reloaded, so an older page answer is ignored. */
  generation: number
}

/** An `album` event of the live stream (server/README.md, "Live updates (shared albums)"). */
export type AlbumEvent = { album: string; entity: 'share' | 'album' | 'asset'; id: string; op: 'upsert' | 'delete' }

export type EventsHandlers = {
  onChange: () => void
  onOpen: () => void
  onFail: () => void
  /** The stream begins, with the library's current number: nothing to fetch for who has it. */
  onHello?: (seq: number) => void
  /** Something changed in an album shared with the user, or in the shares of one of their albums. */
  onAlbum?: (event: AlbumEvent) => void
  /** The stream lost track of shared albums: fetch them all again. */
  onSharedReset?: () => void
  /** Something about the photos of others in the shared library is different: whose there are, or one of them. */
  onOthers?: () => void
  /** The server's change log was reset (a restore): lists fetch again from scratch. */
  onReset?: () => void
}

/** Opens the live stream; calls `onChange` for every library event and `onFail` when the stream cannot be used. */
export type EventsConnector = (handlers: EventsHandlers) => () => void

export const parseAlbumEvent = (data: unknown): AlbumEvent | null => {
  try {
    const value = JSON.parse(String(data)) as Partial<AlbumEvent>
    return typeof value.album === 'string' && typeof value.entity === 'string' ? (value as AlbumEvent) : null
  } catch {
    return null
  }
}

const helloSeq = (data: unknown): number | null => {
  try {
    const { seq } = JSON.parse(String(data)) as { seq?: unknown }
    return typeof seq === 'number' ? seq : null
  } catch {
    return null
  }
}

export const eventSourceConnector: EventsConnector = ({ onChange, onOpen, onFail, onHello, onAlbum, onSharedReset, onOthers, onReset }) => {
  if (typeof EventSource === 'undefined') {
    onFail()
    return () => {}
  }
  const source = new EventSource('/api/events')
  const change = () => onChange()
  source.addEventListener('hello', (e) => {
    const seq = helloSeq((e as MessageEvent).data)
    if (seq === null || !onHello) onChange()
    else onHello(seq)
  })
  source.addEventListener('change', change)
  source.addEventListener('reset', () => {
    onChange()
    onReset?.()
  })
  source.addEventListener('album', (e) => {
    const event = parseAlbumEvent((e as MessageEvent).data)
    if (event) onAlbum?.(event)
  })
  source.addEventListener('shared-reset', () => onSharedReset?.())
  source.addEventListener('others', () => onOthers?.())
  source.addEventListener('open', () => onOpen())
  source.addEventListener('error', () => {
    // CONNECTING: the browser retries by itself (with Last-Event-ID). CLOSED: an HTTP error, so poll instead.
    if (source.readyState === EventSource.CLOSED) onFail()
  })
  return () => source.close()
}

export type ServerStoreOptions = {
  events?: EventsConnector | null
  /** Polling interval when the live stream is not available. */
  pollMs?: number
  /** Coalesces bursts of events into one sync. */
  syncDelayMs?: number
  /** The answers for the first list, if they were asked for before the library opened (`early.ts`). */
  early?: (filter: TimelineFilter) => EarlyAnswers | null
  /** `fetch` for the timeline index (a test seam); the global one by default. */
  timelineFetch?: typeof fetch
}

/** Timeline loaders kept for lists (and filters) visited recently (each holds its index, about 3 MB at 100 000 items). */
export const TIMELINE_LOADERS = 6
/** Rows fetched for timeline tiles that stay in memory; the oldest beyond this are let go (and fetched again if needed). */
export const TIMELINE_ROWS = 4000

type TimelineHandlers = Parameters<TimelineEventsConnector>[0]

const filterOf = (query: LibraryQuery): Filter | null => {
  const q = query.query.trim()
  // The Trash is a list of its own (`GET /api/trash`); a search text does not apply to it.
  if (query.view === 'trash') return { favorite: false, albumId: null, q: '', trash: true }
  if (query.view === 'albums' || query.view === 'shared') return query.album === null ? null : { favorite: false, albumId: query.album, q, trash: false }
  return { favorite: query.view === 'favorites', albumId: null, q, trash: false }
}

const keyOf = (f: Filter) => `${f.trash ? 't' : f.favorite ? 'f' : '-'}\u0000${f.albumId ?? ''}\u0000${f.q.toLowerCase()}`

const EMPTY: ListState = { photos: [], hasMore: false, loading: false, error: false, total: 0 }

export class ServerLibraryStore implements LibraryStore {
  readonly mode = 'server' as const
  readonly canEditAlbums = true
  readonly canShare = true
  readonly canRestore = true
  readonly canEditDates = true
  private rows = new Map<string, Photo>()
  private entries = new Map<string, Entry>()
  private albumRows: AlbumSummary[] = []
  private shared: SharedAlbumsState = { albums: [], loaded: false, loading: false, error: false }
  private sharedRequest = 0
  private shareRevisions = new Map<string, number>()
  /** Moves in album order on their way, per album: they reach the server in the order they were made. */
  private reorders = new Map<string, Promise<void>>()
  /** Albums whose open lists reload when the album-event timer fires (bursts of events coalesce). */
  private albumsToReload = new Set<string>()
  private albumTimer: ReturnType<typeof setTimeout> | undefined
  private albumMetaStale = false
  private totals = { photos: 0, favorites: 0 }
  private storage: StorageState | null = null
  private trashMeta: { total: number | null; retentionDays: number | null } = { total: null, retentionDays: null }
  private token: string | null = null
  /** The number the live stream began with, until it is known whether the store has it. */
  private hello: number | null = null
  private version = 0
  private listeners = new Set<() => void>()
  private noticeListeners = new Set<(n: StoreNotice) => void>()
  private storageListeners = new Set<() => void>()
  private memo = new Map<string, { version: number; state: ListState }>()
  private requested = new Set<string>()
  private favoriteWrites = new Map<string, Promise<void>>()
  private syncing: Promise<void> | null = null
  private syncAgain = false
  private syncTimer: ReturnType<typeof setTimeout> | undefined
  private pollTimer: ReturnType<typeof setInterval> | undefined
  private closeEvents: (() => void) | null = null
  private disposed = false
  private readonly pollMs: number
  private readonly syncDelayMs: number
  private readonly onWake = () => {
    if (typeof document === 'undefined' || document.visibilityState !== 'hidden') this.scheduleSync()
  }

  private readonly api: LibraryApi
  private readonly events: EventsConnector | null
  private readonly timelineFetch: typeof fetch | undefined
  /** Null once the live stream opens: a list asked for before that could miss a change it does not hear about. */
  private early: ServerStoreOptions['early'] | null
  /** Timeline loaders by list key, least recently used first. */
  private timelines = new Map<string, TimelineIndexLoader>()
  private timelineHandlers = new Set<TimelineHandlers>()
  /** Ids whose rows came through `loadPhotos`, least recently used first (the ones that may be let go). */
  private fetchedRows = new Map<string, true>()
  private rowRequests = new Map<string, Promise<void>>()
  /** The first rows of a timeline that opens, on their way: tiles wait for them before they ask for their own. */
  private firstRows: { loader: TimelineIndexLoader; request: Promise<void> } | null = null
  /** Ids the server said are gone or not readable: not asked for again until a sync brings them. */
  private missingRows = new Set<string>()
  /** Ids whose row could not be fetched, until they are asked for again. */
  private failedRows = new Set<string>()
  private meta: MetaState = 'loading'

  constructor(api: LibraryApi, options: ServerStoreOptions = {}) {
    this.api = api
    this.pollMs = options.pollMs ?? 15_000
    this.syncDelayMs = options.syncDelayMs ?? 150
    this.events = options.events === undefined ? eventSourceConnector : options.events
    this.timelineFetch = options.timelineFetch
    this.early = options.early ?? null
  }

  /** Loads counts and albums and opens the live stream. Safe to call again after `dispose` (StrictMode). */
  start() {
    this.disposed = false
    this.early = null
    void this.refreshMeta()
    void this.refreshShared()
    const events = this.events
    let opened = false
    if (events) {
      this.closeEvents = events({
        onAlbum: (event) => {
          this.onAlbumEvent(event)
          for (const handlers of [...this.timelineHandlers]) handlers.onAlbum(event.album)
        },
        onSharedReset: () => {
          for (const album of this.shared.albums) this.albumsToReload.add(album.id)
          this.scheduleAlbumWork()
          for (const handlers of [...this.timelineHandlers]) handlers.onReset()
        },
        onOthers: () => void this.refreshOthers(),
        onReset: () => {
          for (const handlers of [...this.timelineHandlers]) handlers.onReset()
        },
        onChange: () => this.scheduleSync(),
        // When the stream begins, `hello` says whether there is something to fetch. When it comes back, a sync that
        // failed while the connection was gone has to be made up for.
        onOpen: () => {
          this.stopPolling()
          if (opened) this.scheduleSync()
          opened = true
        },
        onHello: (seq) => {
          for (const handlers of [...this.timelineHandlers]) handlers.onChange(seq)
          this.hello = seq
          this.checkHello()
        },
        onFail: () => this.startPolling(),
      })
    } else {
      this.startPolling()
    }
    if (typeof window !== 'undefined') {
      window.addEventListener('online', this.onWake)
      document.addEventListener('visibilitychange', this.onWake)
    }
    for (const loader of this.timelines.values()) loader.start()
    this.leaveTags()
    this.leaveTags = onTagsChanged(this.onTags)
  }

  // --- subscription -------------------------------------------------------------------------------------------

  subscribe = (listener: () => void) => {
    this.listeners.add(listener)
    return () => void this.listeners.delete(listener)
  }

  getVersion = () => this.version

  onNotice(listener: (notice: StoreNotice) => void) {
    this.noticeListeners.add(listener)
    return () => void this.noticeListeners.delete(listener)
  }

  private emit() {
    if (this.disposed) return
    this.version++
    for (const listener of [...this.listeners]) listener()
  }

  onStorageChange(listener: () => void) {
    this.storageListeners.add(listener)
    return () => void this.storageListeners.delete(listener)
  }

  private storageChanged() {
    for (const listener of [...this.storageListeners]) listener()
  }

  private notify(notice: StoreNotice) {
    for (const listener of [...this.noticeListeners]) listener(notice)
  }

  dispose() {
    this.disposed = true
    this.leavePeople()
    this.leaveTags()
    this.closeEvents?.()
    this.closeEvents = null
    this.stopPolling()
    clearTimeout(this.syncTimer)
    clearTimeout(this.albumTimer)
    if (typeof window !== 'undefined') {
      window.removeEventListener('online', this.onWake)
      document.removeEventListener('visibilitychange', this.onWake)
    }
    for (const loader of this.timelines.values()) loader.dispose()
  }

  /** Lists filtered by people: a merge, or a face that was somebody else, changes them without a change to a photo. */
  private readonly leavePeople = onPeopleChanged(() => {
    for (const loader of this.timelines.values()) if (loader.filter.personIds?.length) void loader.load().catch(() => {})
  })

  /** Tags are not part of a photo's row either. The search text finds them by name. */
  private readonly onTags = () => {
    for (const loader of this.timelines.values()) if (loader.filter.tagIds?.length || loader.filter.q?.trim()) void loader.loadAnew().catch(() => {})
  }
  private leaveTags = () => {}

  // --- timeline -----------------------------------------------------------------------------------------------

  /** The loaders' view of this store's live stream (they never open a second one). */
  private readonly timelineEvents: TimelineEventsConnector = (handlers) => {
    this.timelineHandlers.add(handlers)
    return () => void this.timelineHandlers.delete(handlers)
  }

  timeline(query: LibraryQuery): TimelineIndexLoader | null {
    const filter = filterOf(query)
    if (!filter || filter.trash) return null
    // One loader per filtered view: the filter bar's fields and the order are part of the key (their arrays are in a
    // canonical order, see `toServerFilter`), so going back to a recent filter revalidates its index (a 304).
    const sort = query.sort && query.sort !== 'taken-desc' ? query.sort : undefined
    const extra = query.filter && Object.keys(query.filter).length ? query.filter : undefined
    const key = `${keyOf(filter)}\u0000${extra ? JSON.stringify(extra) : ''}\u0000${sort ?? ''}`
    let loader = this.timelines.get(key)
    if (loader) {
      this.timelines.delete(key)
      this.timelines.set(key, loader)
      return loader
    }
    const made: TimelineIndexLoader = new TimelineIndexLoader({
      filter: { ...extra, favorite: filter.favorite, albumId: filter.albumId, q: filter.q || null, sort },
      fetchImpl: this.timelineFetch,
      changes: (since) => this.api.changes(since),
      events: this.timelineEvents,
      onFirstLoad: () => this.loadFirstRows(made),
      syncDelayMs: this.syncDelayMs,
    })
    loader = made
    this.keepTimeline(key, loader)
    if (!this.disposed) loader.start()
    return loader
  }

  takeFound(key: string, filter: TimelineFilter, answer: SearchAnswer): ResultsLoader {
    for (const { asset } of answer.items) {
      this.put(asset)
      this.missingRows.delete(asset.id)
      this.fetchedRows.delete(asset.id)
      this.fetchedRows.set(asset.id, true)
    }
    this.trimFetchedRows()
    const found = new ResultsLoader(filter, answer)
    this.keepTimeline(`search\u0000${key}`, found)
    this.emit()
    return found
  }

  foundBefore(key: string): ResultsLoader | undefined {
    const found = this.timelines.get(`search\u0000${key}`)
    if (!(found instanceof ResultsLoader)) return undefined
    this.keepTimeline(`search\u0000${key}`, found)
    return found
  }

  /** The lists of the last searches. */
  private found(): ResultsLoader[] {
    return [...this.timelines.values()].filter((loader) => loader instanceof ResultsLoader)
  }

  /** Puts a loader last in line, and lets go of the first when there are too many. */
  private keepTimeline(key: string, loader: TimelineIndexLoader) {
    this.timelines.delete(key)
    this.timelines.set(key, loader)
    for (const [oldKey, old] of this.timelines) {
      if (this.timelines.size <= TIMELINE_LOADERS) break
      old.dispose()
      this.timelines.delete(oldKey)
    }
  }

  private albumTimelines(albumId: string): TimelineIndexLoader[] {
    return [...this.timelines.values()].filter((loader) => loader.filter.albumId === albumId)
  }

  private dropAlbumTimelines(albumId: string) {
    for (const [key, loader] of this.timelines) {
      if (loader.filter.albumId !== albumId) continue
      loader.dispose()
      this.timelines.delete(key)
    }
  }

  /** Every loader reads the change feed soon (a write went through; the live event may come later or not at all). */
  private syncTimelines() {
    for (const loader of this.timelines.values()) loader.schedule('sync')
  }

  /**
   * The rows of the first screen, asked for together with the index: one after the other would double the wait for the
   * first picture. When it fails, the tiles ask for their rows themselves. Returns the answer for the index, if both
   * were asked for before the library opened.
   */
  private loadFirstRows(loader: TimelineIndexLoader): Promise<IndexAnswer> | null {
    if (loader.filter.sort === 'album') return null // rows are not listed in that order
    const early = this.early?.(loader.filter) ?? null
    const ask = () => this.api.firstRows(loader.filter)
    const request = (early ? early.rows.catch(ask) : ask())
      .then(
        ({ items, syncToken }) => {
          if (this.disposed) return
          for (const row of items) {
            if (this.rows.has(row.id)) continue
            this.put(row)
            this.fetchedRows.set(row.id, true)
          }
          this.takeToken(syncToken)
          this.trimFetchedRows()
          this.emit()
        },
        () => {},
      )
      .finally(() => {
        if (this.firstRows?.request === request) this.firstRows = null
      })
    this.firstRows = { loader, request }
    return early?.index ?? null
  }

  /** The ids whose rows are on their way with the first rows of their list. */
  private amongFirstRows(ids: readonly string[]): Set<string> {
    const index = this.firstRows?.loader.index
    if (!index) return new Set()
    return new Set(
      ids.filter((id) => {
        const at = index.indexOf(id)
        return at >= 0 && at < FIRST_ROWS
      }),
    )
  }

  loadPhotos(ids: readonly string[]): Promise<void> {
    const waits: Promise<void>[] = []
    let wanted: string[] = []
    for (const id of ids) {
      if (this.fetchedRows.delete(id)) this.fetchedRows.set(id, true)
      if (this.rows.has(id) || this.missingRows.has(id)) continue
      const pending = this.rowRequests.get(id)
      if (pending) waits.push(pending)
      else wanted.push(id)
    }
    const first = this.amongFirstRows(wanted)
    if (first.size && this.firstRows) {
      const request = this.firstRows.request.then(() => {
        for (const id of first) this.rowRequests.delete(id)
        if (!this.disposed) return this.loadPhotos([...first])
      })
      for (const id of first) this.rowRequests.set(id, request)
      waits.push(request)
      wanted = wanted.filter((id) => !first.has(id))
    }
    let retrying = false
    for (const id of wanted) retrying = this.failedRows.delete(id) || retrying
    for (let at = 0; at < wanted.length; at += 500) {
      const chunk = wanted.slice(at, at + 500)
      const request = this.api.rows(chunk).then(
        ({ items, missing }) => {
          for (const id of chunk) this.rowRequests.delete(id)
          if (this.disposed) return
          for (const row of items) {
            this.put(row)
            this.fetchedRows.set(row.id, true)
          }
          for (const id of missing) this.missingRows.add(id)
          this.trimFetchedRows()
          this.emit()
        },
        () => {
          // Offline or a server error: the tiles say so, and ask again when the user does or they come back into view.
          for (const id of chunk) {
            this.rowRequests.delete(id)
            this.failedRows.add(id)
          }
          if (!this.disposed) this.emit()
        },
      )
      for (const id of chunk) this.rowRequests.set(id, request)
      waits.push(request)
    }
    if (retrying) this.emit()
    return Promise.all(waits).then(() => undefined)
  }

  /** Lets go of the rows fetched longest ago beyond `TIMELINE_ROWS`, except those a paged list still shows. */
  private trimFetchedRows() {
    if (this.fetchedRows.size <= TIMELINE_ROWS) return
    const listed = new Set<string>()
    for (const entry of this.entries.values()) for (const id of entry.ids) listed.add(id)
    for (const id of this.fetchedRows.keys()) {
      if (this.fetchedRows.size <= TIMELINE_ROWS * 0.9) break
      this.fetchedRows.delete(id)
      if (!listed.has(id)) this.rows.delete(id)
    }
  }

  // --- reads --------------------------------------------------------------------------------------------------

  list(query: LibraryQuery): ListState {
    const filter = filterOf(query)
    if (!filter) return EMPTY
    const key = keyOf(filter)
    const hit = this.memo.get(key)
    if (hit && hit.version === this.version) return hit.state
    const entry = this.entries.get(key)
    let state: ListState
    if (!entry) state = { ...EMPTY, loading: true, total: null }
    else {
      const photos = entry.ids.map((id) => this.rows.get(id)).filter((p): p is Photo => !!p)
      state = {
        photos,
        hasMore: entry.hasMore,
        loading: !entry.started || (entry.loading && photos.length === 0),
        error: entry.error,
        total: this.totalFor(filter, entry),
      }
    }
    this.memo.set(key, { version: this.version, state })
    return state
  }

  private totalFor(filter: Filter, entry: Entry): number | null {
    if (filter.trash) return this.trashMeta.total ?? (entry.hasMore ? null : entry.ids.length)
    if (filter.q) return entry.hasMore ? null : entry.ids.length
    if (filter.albumId) return this.album(filter.albumId)?.count ?? (entry.hasMore ? null : entry.ids.length)
    return filter.favorite ? this.totals.favorites : this.totals.photos
  }

  photo(id: string) {
    return this.rows.get(id)
  }

  photoState(id: string): PhotoState {
    if (this.rows.has(id)) return 'ready'
    if (this.rowRequests.has(id) || this.requested.has(id)) return 'loading'
    if (this.missingRows.has(id)) return 'missing'
    return this.failedRows.has(id) ? 'failed' : 'unknown'
  }

  metaState() {
    return this.meta
  }

  reloadMeta() {
    this.meta = 'loading'
    this.emit()
    void this.refreshMeta()
  }

  albums() {
    return this.albumRows
  }

  album(id: string) {
    return this.albumRows.find((a) => a.id === id) ?? this.shared.albums.find((a) => a.id === id)
  }

  albumName(id: string) {
    return this.album(id)?.name ?? null
  }

  sharedAlbums() {
    return this.shared
  }

  shareRevision(albumId: string) {
    return this.shareRevisions.get(albumId) ?? 0
  }

  counts() {
    return this.totals
  }

  storageState() {
    return this.storage
  }

  async refreshStorage() {
    await this.refreshTotals()
    return this.storage
  }

  trashInfo() {
    return this.trashMeta
  }

  saveError() {
    return null
  }

  // --- loading ------------------------------------------------------------------------------------------------

  open(query: LibraryQuery) {
    const filter = filterOf(query)
    if (!filter) return
    const entry = this.entry(filter)
    if (!entry.started || entry.error) void this.loadPage(entry, true)
  }

  loadMore(query: LibraryQuery) {
    const filter = filterOf(query)
    if (!filter) return
    const entry = this.entry(filter)
    if (entry.hasMore && !entry.loading && !entry.error) void this.loadPage(entry, false)
  }

  private entry(filter: Filter): Entry {
    const key = keyOf(filter)
    let entry = this.entries.get(key)
    if (!entry) {
      entry = { filter, ids: [], cursor: null, hasMore: false, loading: false, error: false, started: false, generation: 0 }
      this.entries.set(key, entry)
    }
    return entry
  }

  private async loadPage(entry: Entry, first: boolean) {
    if (first) entry.generation++
    const generation = entry.generation
    entry.started = true
    entry.loading = true
    entry.error = false
    this.emit()
    const cursor = first ? null : entry.cursor
    try {
      let page: { items: AssetRow[]; nextCursor: string | null }
      if (entry.filter.trash) {
        const trashed = await this.api.trashPage({ cursor, limit: PAGE_SIZE })
        if (generation === entry.generation && !this.disposed) {
          this.trashMeta = { total: trashed.total, retentionDays: trashed.retentionDays }
        }
        page = trashed
      } else {
        const query: PageQuery = {
          favorite: entry.filter.favorite,
          albumId: entry.filter.albumId,
          q: entry.filter.q,
          cursor,
          limit: PAGE_SIZE,
          // Paged is "Add photos" of an album: only one's own can be added.
          ...(entry.filter.albumId === null && { mine: true }),
        }
        const answer = await this.api.page(query)
        if (generation === entry.generation && !this.disposed) this.takeToken(answer.syncToken)
        page = answer
      }
      if (generation !== entry.generation) return
      if (this.disposed) {
        // Stopped meanwhile (StrictMode remounts): load again when opened next.
        entry.started = false
        entry.loading = false
        return
      }
      const ids = page.items.map((row) => this.put(row).id)
      entry.ids = first ? ids : [...entry.ids, ...ids.filter((id) => !entry.ids.includes(id))]
      entry.cursor = page.nextCursor
      entry.hasMore = page.nextCursor !== null
      entry.loading = false
    } catch {
      if (generation !== entry.generation) return
      entry.loading = false
      entry.error = true
    }
    this.emit()
  }

  requestPhoto(id: string) {
    if (this.rows.has(id) || this.requested.has(id)) return
    this.requested.add(id)
    this.failedRows.delete(id)
    this.emit()
    void this.api
      .asset(id)
      .then((row) => {
        this.put(row)
      })
      .catch((error: unknown) => {
        ;(isApiError(error) && error.status === 404 ? this.missingRows : this.failedRows).add(id)
      })
      .finally(() => {
        this.requested.delete(id)
        this.emit()
      })
  }

  private put(row: AssetRow): Photo {
    const photo = rowToPhoto(row)
    this.rows.set(photo.id, photo)
    return photo
  }

  private async refreshMeta() {
    try {
      const [summary, albums] = await Promise.all([this.api.summary(), this.api.albums()])
      if (this.disposed) return
      this.takeSummary(summary)
      this.takeToken(summary.syncToken)
      this.setAlbums(albums)
      this.meta = 'ready'
      this.emit()
    } catch {
      // What was known stays; only a first answer that never came is a failure to show. The next sync asks again.
      if (this.disposed || this.meta === 'ready') return
      this.meta = 'failed'
      this.emit()
    }
  }

  private takeSummary(summary: LibrarySummary) {
    this.totals = { photos: summary.assets, favorites: summary.favorites }
    this.storage = summary.storage ?? 'connected'
  }

  private setAlbums(albums: AlbumRow[]) {
    this.albumRows = albums.map(albumToSummary)
  }

  /** Fetches the albums shared with the user. A later call wins over an earlier one still on its way. */
  async refreshShared() {
    const request = ++this.sharedRequest
    this.shared = { ...this.shared, loading: true, error: false }
    this.emit()
    try {
      const rows = await this.api.sharedAlbums()
      if (request !== this.sharedRequest || this.disposed) return
      const albums = rows.map(albumToSummary)
      const gone = this.shared.albums.filter((a) => !albums.some((b) => b.id === a.id))
      for (const album of gone) this.forgetAlbum(album.id)
      this.shared = { albums, loaded: true, loading: false, error: false }
    } catch {
      if (request !== this.sharedRequest || this.disposed) return
      this.shared = { ...this.shared, loading: false, error: true }
    }
    this.emit()
  }

  /** Drops the lists of an album the user can no longer see (left, revoked, deleted). */
  private forgetAlbum(albumId: string) {
    for (const [key, entry] of this.entries) if (entry.filter.albumId === albumId) this.entries.delete(key)
    this.dropAlbumTimelines(albumId)
  }

  private onAlbumEvent(event: AlbumEvent) {
    // What the user may know about a photo's location can change without the photo changing (OP-063).
    if (event.entity !== 'asset') clearDetailCache()
    const own = this.albumRows.some((a) => a.id === event.album)
    if (own) {
      if (event.entity === 'share') {
        this.shareRevisions.set(event.album, this.shareRevision(event.album) + 1)
        this.emit()
      }
      // A contributor's photos live in their library, so the owner's change feed does not carry them.
      if (event.entity === 'asset') this.albumsToReload.add(event.album)
      this.albumMetaStale = true
    } else if (event.entity !== 'share' || event.op !== 'delete') {
      // Shared with the user (or just shared): the refetched list says what it is now.
      this.albumsToReload.add(event.album)
    }
    this.scheduleAlbumWork()
  }

  albumAdded(albumId: string) {
    this.albumsToReload.add(albumId)
    if (this.albumRows.some((a) => a.id === albumId)) this.albumMetaStale = true
    this.scheduleAlbumWork()
  }

  private scheduleAlbumWork() {
    if (this.disposed) return
    clearTimeout(this.albumTimer)
    this.albumTimer = setTimeout(() => void this.runAlbumWork(), this.syncDelayMs)
  }

  private async runAlbumWork() {
    const reload = [...this.albumsToReload]
    this.albumsToReload.clear()
    const meta = this.albumMetaStale
    this.albumMetaStale = false
    await Promise.all([
      this.refreshShared(),
      meta
        ? this.api.albums().then(
            (albums) => {
              if (this.disposed) return
              this.setAlbums(albums)
              this.emit()
            },
            () => {},
          )
        : Promise.resolve(),
    ])
    if (this.disposed) return
    for (const id of reload) if (this.album(id)) this.reloadAlbum(id)
  }

  // --- sync ---------------------------------------------------------------------------------------------------

  /**
   * The first answer that carries a sync token is where the store starts. One from before that (answers overtake each
   * other) moves it back: what changed in between is read again.
   */
  private takeToken(token: string) {
    if (this.token === null) this.token = token
    else if (Number(token) < Number(this.token)) {
      this.token = token
      this.scheduleSync()
    }
    this.checkHello()
  }

  /** Asks for changes only when the live stream began somewhere else than the store. */
  private checkHello() {
    if (this.hello === null || this.token === null) return
    if (String(this.hello) !== this.token) this.scheduleSync()
    this.hello = null
  }

  private scheduleSync() {
    if (this.disposed) return
    clearTimeout(this.syncTimer)
    this.syncTimer = setTimeout(() => void this.sync(), this.syncDelayMs)
  }

  private startPolling() {
    if (this.pollTimer !== undefined || this.disposed) return
    this.pollTimer = setInterval(() => void this.sync(), this.pollMs)
  }

  private stopPolling() {
    clearInterval(this.pollTimer)
    this.pollTimer = undefined
  }

  /** Pulls every change after the store's token. Concurrent calls share one run (plus one more if asked meanwhile). */
  sync(): Promise<void> {
    for (const handlers of [...this.timelineHandlers]) handlers.onChange()
    if (this.syncing) {
      this.syncAgain = true
      return this.syncing
    }
    this.syncing = this.runSync().finally(() => {
      this.syncing = null
      if (this.syncAgain && !this.disposed) {
        this.syncAgain = false
        void this.sync()
      }
    })
    return this.syncing
  }

  private async runSync() {
    if (this.token === null) {
      await this.refreshMeta()
      if (this.token === null) return
    }
    let touched = false
    try {
      for (let round = 0; round < 50; round++) {
        const since: string = this.token
        const changes = await this.api.changes(since)
        if (this.disposed) return
        touched = this.apply(changes) || touched
        // Moved back meanwhile (`takeToken`): the next sync goes on from there.
        if (this.token !== since) break
        this.token = changes.next
        if (!changes.more) break
      }
    } catch (error) {
      if (isApiError(error) && error.status === 410) return this.reset()
      return
    }
    if (touched) {
      this.emit()
      void this.refreshTotals()
    }
  }

  private async refreshTotals() {
    try {
      const summary = await this.api.summary()
      if (this.disposed) return
      this.takeSummary(summary)
      this.emit()
    } catch {
      // Counts catch up on the next change.
    }
  }

  /** The rows of others that were used last are replaced where they are; those that are gone, and older ones, go. */
  private async refreshOthers() {
    this.missingRows.clear()
    for (const loader of this.timelines.values()) if (!loader.filter.albumId) loader.schedule('refetch')
    void this.refreshTotals()
    const foreign = [...this.fetchedRows.keys()].filter((id) => (this.rows.get(id)?.server?.ownerName ?? null) !== null)
    const latest = foreign.slice(-500)
    const drop = (ids: Iterable<string>) => {
      for (const id of ids) {
        this.rows.delete(id)
        this.fetchedRows.delete(id)
      }
    }
    drop(foreign.slice(0, -500))
    if (latest.length) {
      try {
        const { items, missing } = await this.api.rows(latest)
        if (this.disposed) return
        for (const row of items) this.put(row)
        drop(missing)
      } catch {
        // Not known any more whether they may be seen: tiles ask for them again.
        drop(latest)
      }
    }
    clearDetailCache()
    this.emit()
  }

  /** The server says our token is no good (a restore): start over. */
  private async reset() {
    this.token = null
    this.rows.clear()
    this.fetchedRows.clear()
    this.missingRows.clear()
    this.failedRows.clear()
    for (const loader of this.timelines.values()) loader.schedule('refetch')
    for (const entry of this.entries.values()) {
      entry.ids = []
      entry.started = false
      entry.cursor = null
      entry.hasMore = false
    }
    this.emit()
    await Promise.all([this.refreshMeta(), this.refreshShared()])
    for (const entry of this.entries.values()) void this.loadPage(entry, true)
  }

  private matches(filter: Filter, photo: Photo): boolean {
    // A row in a change set is never in the trash (trashed assets arrive as tombstones): it only leaves that list.
    if (filter.trash) return false
    if (filter.favorite && !photo.favorite) return false
    if (filter.q && !(photo.server?.fileName ?? photo.name).toLowerCase().includes(filter.q.toLowerCase())) return false
    return true
  }

  /** Puts a row where it belongs in each loaded list. Album lists only update rows they already hold. */
  private place(photo: Photo) {
    for (const entry of this.entries.values()) {
      if (!entry.started) continue
      const at = entry.ids.indexOf(photo.id)
      const belongs = this.matches(entry.filter, photo) && (entry.filter.albumId === null || at >= 0)
      if (at >= 0) entry.ids.splice(at, 1)
      if (!belongs) continue
      let index = entry.ids.findIndex((id) => {
        const other = this.rows.get(id)
        return other !== undefined && compareRows(photo, other) < 0
      })
      if (index < 0) {
        // After everything loaded: keep it only when the list is complete, else a later page brings it.
        if (entry.hasMore) continue
        index = entry.ids.length
      }
      entry.ids.splice(index, 0, photo.id)
    }
  }

  private drop(id: string) {
    this.rows.delete(id)
    for (const entry of this.entries.values()) {
      const at = entry.ids.indexOf(id)
      if (at >= 0) entry.ids.splice(at, 1)
    }
  }

  /** Applies a change set; true when anything visible changed. */
  private apply(changes: Changes): boolean {
    const trash = this.trashEntry()
    const inTrash = new Set(trash?.ids)
    // The Trash list is reloaded when something left the library (it may have been trashed) or came back out of it.
    const trashStale = !!trash && (changes.removedAssets.length > 0 || changes.assets.some((row) => inTrash.has(row.id)))
    const fresh = changes.removedAssets.length > 0 || changes.assets.some((row) => !this.rows.has(row.id))
    for (const row of changes.assets) {
      this.missingRows.delete(row.id)
      this.place(this.put(row))
    }
    for (const id of changes.removedAssets) this.drop(id)
    if (changes.removedAssets.length) for (const found of this.found()) found.removeIds(changes.removedAssets)
    if (fresh) this.storageChanged()
    if (trash && trashStale) void this.loadPage(trash, true)
    if (changes.albums.length || changes.removedAlbums.length) {
      const byId = new Map(this.albumRows.map((a) => [a.id, a]))
      for (const album of changes.albums) byId.set(album.id, albumToSummary(album))
      for (const id of changes.removedAlbums) byId.delete(id)
      this.albumRows = [...byId.values()].sort((a, b) => a.name.localeCompare(b.name) || (a.id < b.id ? -1 : 1))
      // Membership may have changed: reload the album lists that are open.
      for (const album of changes.albums) {
        const entry = [...this.entries.values()].find((e) => e.filter.albumId === album.id && e.started)
        if (entry) void this.loadPage(entry, true)
      }
      for (const id of changes.removedAlbums) {
        for (const [key, entry] of this.entries) if (entry.filter.albumId === id) this.entries.delete(key)
      }
    }
    return changes.assets.length + changes.removedAssets.length + changes.albums.length + changes.removedAlbums.length > 0
  }

  private trashEntry(): Entry | undefined {
    const entry = this.entries.get(keyOf({ favorite: false, albumId: null, q: '', trash: true }))
    return entry?.started ? entry : undefined
  }

  /** Takes items out of the loaded Trash list at once (restore and purge are optimistic); the count of items removed. */
  private dropFromTrash(ids: string[]): number {
    const entry = this.trashEntry()
    if (!entry) return 0
    const before = entry.ids.length
    const gone = new Set(ids)
    entry.ids = entry.ids.filter((id) => !gone.has(id))
    for (const id of gone) this.rows.delete(id)
    const removed = before - entry.ids.length
    if (this.trashMeta.total !== null) this.trashMeta = { ...this.trashMeta, total: Math.max(0, this.trashMeta.total - removed) }
    this.emit()
    return removed
  }

  private reloadTrash() {
    const entry = this.trashEntry()
    if (entry) void this.loadPage(entry, true)
  }

  // --- writes -------------------------------------------------------------------------------------------------

  addPhotos() {
    // Files go through the upload queue on a server; new photos arrive by sync.
  }

  toggleFavorite(id: string) {
    const current = this.rows.get(id)
    if (!current) return
    const wanted = !current.favorite
    this.setFavoriteLocally(current, wanted)
    // Writes to one photo go one after another, each with the revision the previous answer returned.
    const previous = this.favoriteWrites.get(id) ?? Promise.resolve()
    const run = previous.then(() => this.sendFavorite(id, wanted))
    this.favoriteWrites.set(id, run)
    void run.finally(() => {
      if (this.favoriteWrites.get(id) === run) this.favoriteWrites.delete(id)
    })
  }

  private setFavoriteLocally(photo: Photo, favorite: boolean) {
    if (photo.favorite !== favorite) this.totals = { ...this.totals, favorites: this.totals.favorites + (favorite ? 1 : -1) }
    const next = { ...photo, favorite }
    this.rows.set(photo.id, next)
    this.place(next)
    // Favorites shows it no longer at once; a new favorite arrives there through the change feed once it is saved.
    if (!favorite) for (const loader of this.timelines.values()) if (loader.filter.favorite) loader.removeIds([photo.id])
    this.emit()
  }

  private async sendFavorite(id: string, wanted: boolean) {
    try {
      const row = await this.api.setFavorite(id, wanted, this.rows.get(id)?.server?.rev)
      this.place(this.put(row))
      this.emit()
      this.syncTimelines()
    } catch (error) {
      const latest = isApiError(error) && error.status === 412 ? (error.detail.asset as AssetRow | undefined) : undefined
      if (latest) {
        this.place(this.put(latest))
        this.notify('conflict')
        this.emit()
      } else {
        const photo = this.rows.get(id)
        if (photo) this.setFavoriteLocally(photo, !wanted)
        this.notify('favoriteFailed')
        for (const loader of this.timelines.values()) if (loader.filter.favorite) loader.schedule('refetch')
      }
      void this.refreshTotals()
    }
  }

  async editDates(ids: string[], edit: DateEdit): Promise<DateOutcome> {
    try {
      const single = ids.length === 1 ? ids[0]! : null
      if (single !== null && (edit.mode === 'set' || edit.mode === 'revert')) {
        // One photo: If-Match on the revision this client saw, so another device's edit is not overwritten.
        const row = await this.api.setDate(single, edit, this.rows.get(single)?.server?.rev)
        this.place(this.put(row))
        this.emit()
        void this.sync()
        return { changed: 1, skipped: 0 }
      }
      const result = await this.api.editDates(ids, edit)
      void this.sync()
      return { changed: result.count, skipped: result.skipped.length }
    } catch (error) {
      const latest = isApiError(error) && error.status === 412 ? (error.detail.asset as AssetRow | undefined) : undefined
      if (latest) {
        this.place(this.put(latest))
        this.emit()
      }
      throw error
    }
  }

  async editLocations(ids: string[], edit: LocationEdit): Promise<LocationOutcome> {
    const outcome = { changed: 0, skipped: 0 }
    const gone = new Set<string>()
    try {
      if (ids.length === 1) {
        const id = ids[0]!
        const row = await this.api.setLocation(id, edit, this.rows.get(id)?.server?.rev)
        this.place(this.put(row))
        outcome.changed = 1
      } else {
        for (let at = 0; at < ids.length; at += MAX_IDS) {
          const result = await this.api.editLocations(ids.slice(at, at + MAX_IDS), edit)
          outcome.changed += result.count
          outcome.skipped += result.skipped.length
          for (const { id } of result.skipped) gone.add(id)
        }
      }
      if (edit.mode === 'set') {
        const placed = ids.filter((id) => !gone.has(id))
        for (const loader of this.timelines.values()) if (loader.filter.hasLocation === false) loader.removeIds(placed)
      }
      return outcome
    } catch (error) {
      const latest = isApiError(error) && error.status === 412 ? (error.detail.asset as AssetRow | undefined) : undefined
      if (latest) this.place(this.put(latest))
      throw error
    } finally {
      this.emit()
      void this.sync()
    }
  }

  removePhotos(ids: string[]) {
    const removed = ids.map((id) => this.rows.get(id)).filter((p): p is Photo => !!p)
    for (const id of ids) this.drop(id)
    this.totals = {
      photos: Math.max(0, this.totals.photos - removed.length),
      favorites: Math.max(0, this.totals.favorites - removed.filter((p) => p.favorite).length),
    }
    for (const loader of this.timelines.values()) loader.removeIds(ids)
    this.emit()
    this.api.trash(ids).then(
      () => {
        void this.refreshMeta()
        this.reloadTrash()
        this.storageChanged()
      },
      () => {
        for (const photo of removed) {
          this.rows.set(photo.id, photo)
          this.place(photo)
        }
        for (const loader of this.timelines.values()) loader.schedule('refetch')
        this.notify('removeFailed')
        void this.refreshMeta()
        this.emit()
      },
    )
  }

  private upsertAlbum(album: AlbumRow): AlbumSummary {
    const summary = albumToSummary(album)
    this.albumRows = [...this.albumRows.filter((a) => a.id !== album.id), summary].sort(
      (a, b) => a.name.localeCompare(b.name) || (a.id < b.id ? -1 : 1),
    )
    return summary
  }

  private reloadAlbum(albumId: string) {
    for (const entry of this.entries.values()) if (entry.filter.albumId === albumId && entry.started) void this.loadPage(entry, true)
    for (const loader of this.albumTimelines(albumId)) loader.schedule('refetch')
  }

  private async albumWrite<T>(run: () => Promise<T>): Promise<T> {
    try {
      return await run()
    } catch (error) {
      this.notify('albumFailed')
      throw error
    }
  }

  async addToAlbum(target: { albumId: string } | { name: string }, ids: string[]) {
    return this.albumWrite(async () => {
      let summary: AlbumSummary
      if ('name' in target) {
        summary = this.upsertAlbum(await this.api.createAlbum(target.name, ids))
      } else if (this.isShared(target.albumId)) {
        // A contributor adding their own photos to someone else's album.
        await this.api.addToAlbum(target.albumId, ids)
        await this.refreshShared()
        this.reloadAlbum(target.albumId)
        summary = this.album(target.albumId) ?? { id: target.albumId, name: '', count: 0, coverUrl: null }
      } else {
        await this.api.addToAlbum(target.albumId, ids)
        const fresh = (await this.api.albums()).find((a) => a.id === target.albumId)
        summary = fresh ? this.upsertAlbum(fresh) : (this.albumRows.find((a) => a.id === target.albumId) as AlbumSummary)
        this.reloadAlbum(target.albumId)
      }
      this.emit()
      return summary
    })
  }

  private isShared(albumId: string) {
    return !this.albumRows.some((a) => a.id === albumId) && this.shared.albums.some((a) => a.id === albumId)
  }

  async removeFromAlbum(albumId: string, ids: string[]) {
    return this.albumWrite(async () => {
      const count = await this.api.removeFromAlbum(albumId, ids)
      if (this.isShared(albumId)) {
        // The server skipped photos other people added: the album's list says what is left.
        await this.refreshShared()
        this.reloadAlbum(albumId)
        return count
      }
      for (const entry of this.entries.values()) {
        if (entry.filter.albumId === albumId) entry.ids = entry.ids.filter((id) => !ids.includes(id))
      }
      for (const loader of this.albumTimelines(albumId)) loader.removeIds(ids)
      this.setAlbums(await this.api.albums())
      this.emit()
      return count
    })
  }

  async leaveAlbum(albumId: string) {
    try {
      await this.api.leaveAlbum(albumId)
    } catch (error) {
      this.notify('leaveFailed')
      throw error
    }
    this.shared = { ...this.shared, albums: this.shared.albums.filter((a) => a.id !== albumId) }
    this.forgetAlbum(albumId)
    this.emit()
  }

  reorderAlbum(albumId: string, ids: string[], beforeId: string | null): Promise<void> {
    const shown = () => this.albumTimelines(albumId).filter((loader) => loader.filter.sort === 'album')
    for (const loader of shown()) loader.moveIds(ids, beforeId)
    const sent = (this.reorders.get(albumId) ?? Promise.resolve()).then(async () => {
      // Chunks in front of the same photo, in order, land as one move.
      for (let at = 0; at < ids.length; at += 1000) await this.api.reorderAlbum(albumId, ids.slice(at, at + 1000), beforeId)
    })
    const settled: Promise<void> = sent
      .catch(() => this.notify('albumFailed'))
      .then(() => {
        if (this.reorders.get(albumId) !== settled) return
        this.reorders.delete(albumId)
        // The server's order, which also has what others moved meanwhile (or undoes a refused move).
        for (const loader of shown()) loader.schedule('refetch')
      })
    this.reorders.set(albumId, settled)
    return sent
  }

  async renameAlbum(albumId: string, name: string) {
    await this.albumWrite(async () => {
      this.upsertAlbum(await this.api.renameAlbum(albumId, name))
      this.emit()
    })
  }

  async setAlbumCover(albumId: string, assetId: string | null) {
    await this.albumWrite(async () => {
      this.upsertAlbum(await this.api.setAlbumCover(albumId, assetId))
      this.emit()
    })
  }

  /** Every photo of an album: the loaded list when it is complete, else every page fetched now (not kept as a list). */
  async albumPhotos(albumId: string): Promise<Photo[]> {
    const entry = this.entries.get(keyOf({ favorite: false, albumId, q: '', trash: false }))
    if (entry?.started && !entry.loading && !entry.error && !entry.hasMore) {
      return entry.ids.map((id) => this.rows.get(id)).filter((p): p is Photo => !!p)
    }
    const photos: Photo[] = []
    let cursor: string | null = null
    // A bound on pages, so a server that keeps answering with a cursor cannot loop forever.
    for (let page = 0; page < 1000; page++) {
      const answer = await this.api.page({ albumId, cursor, limit: 500 })
      for (const row of answer.items) photos.push(this.put(row))
      cursor = answer.nextCursor
      if (cursor === null) break
    }
    return photos
  }

  /** Undo of a trash: takes the photos back out and pulls the change log so they return to every list. */
  async restorePhotos(ids: string[]) {
    // From the Trash page the photos leave its list at once; from an Undo they are not in it.
    this.dropFromTrash(ids)
    try {
      await this.api.restore(ids)
    } catch (error) {
      this.notify('restoreFailed')
      this.reloadTrash()
      throw error
    }
    for (const id of ids) this.requested.delete(id)
    await this.sync()
    for (const found of this.found()) found.bringBack(ids)
    void this.refreshMeta()
    this.storageChanged()
  }

  async purgePhotos(ids: string[]) {
    this.dropFromTrash(ids)
    try {
      await this.api.purge(ids)
    } catch (error) {
      this.notify('purgeFailed')
      this.reloadTrash()
      throw error
    }
    this.storageChanged()
  }

  async emptyTrash() {
    const entry = this.trashEntry()
    if (entry) {
      for (const id of entry.ids) this.rows.delete(id)
      entry.ids = []
      entry.hasMore = false
      entry.loading = false
      entry.generation++
    }
    this.trashMeta = { ...this.trashMeta, total: 0 }
    this.emit()
    try {
      await this.api.emptyTrash()
    } catch (error) {
      this.notify('purgeFailed')
      this.reloadTrash()
      throw error
    }
    this.storageChanged()
  }

  async deleteAlbum(albumId: string) {
    await this.albumWrite(async () => {
      await this.api.deleteAlbum(albumId)
      this.albumRows = this.albumRows.filter((a) => a.id !== albumId)
      for (const [key, entry] of this.entries) if (entry.filter.albumId === albumId) this.entries.delete(key)
      this.dropAlbumTimelines(albumId)
      this.emit()
    })
  }

  async retry(id: string) {
    try {
      this.place(this.put(await this.api.retry(id)))
      this.emit()
      this.syncTimelines()
    } catch {
      this.notify('retryFailed')
    }
  }
}
