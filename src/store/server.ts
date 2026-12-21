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
 *  - Writes are optimistic: a favorite shows at once and is sent with `If-Match` on the row's revision. A conflict
 *    takes the server's row and says so; any other failure puts the old state back and says so.
 */
import { isApiError } from '../api/http'
import type { AlbumSummary, Photo } from '../types'
import { PAGE_SIZE, type AlbumRow, type AssetRow, type Changes, type LibraryApi, type PageQuery } from './api'
import { albumToSummary, compareRows, rowToPhoto } from './rows'
import type { LibraryQuery, LibraryStore, ListState, StoreNotice } from './types'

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

/** Opens the live stream; calls `onChange` for every event and `onFail` when the stream cannot be used. */
export type EventsConnector = (handlers: { onChange: () => void; onOpen: () => void; onFail: () => void }) => () => void

export const eventSourceConnector: EventsConnector = ({ onChange, onOpen, onFail }) => {
  if (typeof EventSource === 'undefined') {
    onFail()
    return () => {}
  }
  const source = new EventSource('/api/events')
  const change = () => onChange()
  source.addEventListener('hello', change)
  source.addEventListener('change', change)
  source.addEventListener('reset', change)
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
}

const filterOf = (query: LibraryQuery): Filter | null => {
  const q = query.query.trim()
  // The Trash is a list of its own (`GET /api/trash`); a search text does not apply to it.
  if (query.view === 'trash') return { favorite: false, albumId: null, q: '', trash: true }
  if (query.view === 'albums') return query.album === null ? null : { favorite: false, albumId: query.album, q, trash: false }
  return { favorite: query.view === 'favorites', albumId: null, q, trash: false }
}

const keyOf = (f: Filter) => `${f.trash ? 't' : f.favorite ? 'f' : '-'}\u0000${f.albumId ?? ''}\u0000${f.q.toLowerCase()}`

const EMPTY: ListState = { photos: [], hasMore: false, loading: false, error: false, total: 0 }

export class ServerLibraryStore implements LibraryStore {
  readonly mode = 'server' as const
  readonly canEditAlbums = true
  readonly canRestore = true
  private rows = new Map<string, Photo>()
  private entries = new Map<string, Entry>()
  private albumRows: AlbumSummary[] = []
  private totals = { photos: 0, favorites: 0 }
  private trashMeta: { total: number | null; retentionDays: number | null } = { total: null, retentionDays: null }
  private token: string | null = null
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

  constructor(api: LibraryApi, options: ServerStoreOptions = {}) {
    this.api = api
    this.pollMs = options.pollMs ?? 15_000
    this.syncDelayMs = options.syncDelayMs ?? 150
    this.events = options.events === undefined ? eventSourceConnector : options.events
  }

  /** Loads counts and albums and opens the live stream. Safe to call again after `dispose` (StrictMode). */
  start() {
    this.disposed = false
    void this.refreshMeta()
    const events = this.events
    if (events) {
      this.closeEvents = events({
        onChange: () => this.scheduleSync(),
        onOpen: () => {
          this.stopPolling()
          this.scheduleSync()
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
    this.closeEvents?.()
    this.closeEvents = null
    this.stopPolling()
    clearTimeout(this.syncTimer)
    if (typeof window !== 'undefined') {
      window.removeEventListener('online', this.onWake)
      document.removeEventListener('visibilitychange', this.onWake)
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
    if (filter.albumId) return this.albumRows.find((a) => a.id === filter.albumId)?.count ?? (entry.hasMore ? null : entry.ids.length)
    return filter.favorite ? this.totals.favorites : this.totals.photos
  }

  photo(id: string) {
    return this.rows.get(id)
  }

  albums() {
    return this.albumRows
  }

  albumName(id: string) {
    return this.albumRows.find((a) => a.id === id)?.name ?? null
  }

  counts() {
    return this.totals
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
        }
        const answer = await this.api.page(query)
        if (generation === entry.generation && !this.disposed) this.token ??= answer.syncToken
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
    void this.api
      .asset(id)
      .then((row) => {
        this.put(row)
        this.emit()
      })
      .catch(() => {})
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
      this.totals = { photos: summary.assets, favorites: summary.favorites }
      this.token ??= summary.syncToken
      this.setAlbums(albums)
      this.emit()
    } catch {
      // The lists report their own errors; counts stay as they were.
    }
  }

  private setAlbums(albums: AlbumRow[]) {
    this.albumRows = albums.map(albumToSummary)
  }

  // --- sync ---------------------------------------------------------------------------------------------------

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
        const changes = await this.api.changes(this.token)
        if (this.disposed) return
        touched = this.apply(changes) || touched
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
      this.totals = { photos: summary.assets, favorites: summary.favorites }
      this.emit()
    } catch {
      // Counts catch up on the next change.
    }
  }

  /** The server says our token is no good (a restore): start over. */
  private async reset() {
    this.token = null
    this.rows.clear()
    for (const entry of this.entries.values()) {
      entry.ids = []
      entry.started = false
      entry.cursor = null
      entry.hasMore = false
    }
    this.emit()
    await this.refreshMeta()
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
    for (const row of changes.assets) this.place(this.put(row))
    for (const id of changes.removedAssets) this.drop(id)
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
    this.emit()
  }

  private async sendFavorite(id: string, wanted: boolean) {
    try {
      const row = await this.api.setFavorite(id, wanted, this.rows.get(id)?.server?.rev)
      this.place(this.put(row))
      this.emit()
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
      }
      void this.refreshTotals()
    }
  }

  removePhotos(ids: string[]) {
    const removed = ids.map((id) => this.rows.get(id)).filter((p): p is Photo => !!p)
    for (const id of ids) this.drop(id)
    this.totals = {
      photos: Math.max(0, this.totals.photos - removed.length),
      favorites: Math.max(0, this.totals.favorites - removed.filter((p) => p.favorite).length),
    }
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

  async removeFromAlbum(albumId: string, ids: string[]) {
    await this.albumWrite(async () => {
      await this.api.removeFromAlbum(albumId, ids)
      for (const entry of this.entries.values()) {
        if (entry.filter.albumId === albumId) entry.ids = entry.ids.filter((id) => !ids.includes(id))
      }
      this.setAlbums(await this.api.albums())
      this.emit()
    })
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
      this.emit()
    })
  }

  async retry(id: string) {
    try {
      this.place(this.put(await this.api.retry(id)))
      this.emit()
    } catch {
      this.notify('retryFailed')
    }
  }
}
