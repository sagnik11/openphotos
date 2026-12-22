import { i18n } from '../i18n'
import type { AlbumSummary, Photo } from '../types'
import type { DateOutcome, LibraryQuery, LibraryStore, ListState, LocationOutcome, SharedAlbumsState, StoreNotice } from './types'
import { visiblePhotos } from './visible'

/**
 * Persistence of the browser-only library (0.1.0): one JSON array under `openphotos.library`.
 * `save` throws when the data could not be written.
 */
export interface LocalPersistence {
  load(): Photo[]
  save(photos: Photo[]): void
}

export const STORAGE_KEY = 'openphotos.library'
const seed: Photo[] = []

export const localStorageStore: LocalPersistence = {
  load() {
    try {
      const value = JSON.parse(localStorage.getItem(STORAGE_KEY) || 'null')
      return Array.isArray(value) ? value : seed
    } catch {
      return seed
    }
  },
  save(photos) {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(photos))
  },
}

const isQuota = (e: unknown) =>
  e instanceof DOMException && (e.name === 'QuotaExceededError' || e.code === 22 || e.code === 1014)

/** A plain-language message saying what was not saved, or null when the save worked. */
export function trySave(store: LocalPersistence, photos: Photo[]): string | null {
  try {
    store.save(photos)
    return null
  } catch (e) {
    return i18n.t('storage.notSaved', {
      count: photos.length,
      reason: isQuota(e) ? 'quota' : 'refused',
    })
  }
}

const NO_SHARED: SharedAlbumsState = { albums: [], loaded: true, loading: false, error: false }

const unsupported = () => Promise.reject(new Error('not available in the browser-only library'))

/** The browser-only library: everything in memory, written to localStorage after each change. */
export class LocalLibraryStore implements LibraryStore {
  readonly mode = 'local' as const
  readonly canEditAlbums = false
  readonly canShare = false
  readonly canRestore = false
  readonly canEditDates = false
  editDates(): Promise<DateOutcome> {
    return Promise.reject(new Error('dates cannot be edited in the browser-only library'))
  }
  editLocations(): Promise<LocationOutcome> {
    return Promise.reject(new Error('locations cannot be edited in the browser-only library'))
  }
  private photos: Photo[]
  private error: string | null = null
  private version = 0
  private listeners = new Set<() => void>()
  private memo = new Map<string, { version: number; state: ListState }>()

  private persistence: LocalPersistence

  constructor(persistence: LocalPersistence = localStorageStore) {
    this.persistence = persistence
    this.photos = persistence.load()
  }

  subscribe = (listener: () => void) => {
    this.listeners.add(listener)
    return () => void this.listeners.delete(listener)
  }

  getVersion = () => this.version

  private set(photos: Photo[]) {
    this.photos = photos
    this.error = trySave(this.persistence, photos)
    this.version++
    for (const listener of [...this.listeners]) listener()
  }

  list(query: LibraryQuery): ListState {
    const key = `${query.view}\u0000${query.album ?? ''}\u0000${query.query}`
    const hit = this.memo.get(key)
    if (hit && hit.version === this.version) return hit.state
    const photos = visiblePhotos(this.photos, query.view, query.album, query.query)
    const state: ListState = { photos, hasMore: false, loading: false, error: false, total: photos.length }
    this.memo.set(key, { version: this.version, state })
    return state
  }

  storageState() {
    return null
  }

  async refreshStorage() {
    return null
  }

  trashInfo() {
    return { total: null, retentionDays: null }
  }

  open() {}
  loadMore() {}
  requestPhoto() {}

  /** The browser-only library has no timeline index: its grid keeps the 0.1.0 masonry columns. */
  timeline() {
    return null
  }

  loadPhotos() {
    return Promise.resolve()
  }

  photo(id: string) {
    return this.photos.find((p) => p.id === id)
  }

  albums(): AlbumSummary[] {
    const counts = new Map<string, number>()
    for (const p of this.photos) counts.set(p.album, (counts.get(p.album) ?? 0) + 1)
    return [...counts].map(([name, count]) => ({ id: name, name, count, coverUrl: null }))
  }

  album(id: string) {
    return this.albums().find((a) => a.id === id)
  }

  sharedAlbums(): SharedAlbumsState {
    return NO_SHARED
  }

  shareRevision() {
    return 0
  }

  /** Album ids are names here; an unknown name still titles the (empty) page, as in 0.1.0. */
  albumName(id: string) {
    return id
  }

  photoState(id: string) {
    return this.photo(id) ? ('ready' as const) : ('unknown' as const)
  }

  metaState() {
    return 'ready' as const
  }

  reloadMeta() {}

  counts() {
    return { photos: this.photos.length, favorites: this.photos.filter((p) => p.favorite).length }
  }

  saveError() {
    return this.error
  }

  // A batch is inserted once, keeping the order it was selected in.
  addPhotos(batch: Photo[]) {
    this.set([...batch, ...this.photos])
  }

  toggleFavorite(id: string) {
    this.set(this.photos.map((p) => (p.id === id ? { ...p, favorite: !p.favorite } : p)))
  }

  removePhotos(ids: string[]) {
    this.set(this.photos.filter((p) => !ids.includes(p.id)))
  }

  addToAlbum = unsupported
  removeFromAlbum = unsupported
  reorderAlbum = unsupported
  renameAlbum = unsupported
  deleteAlbum = unsupported
  setAlbumCover = unsupported
  albumPhotos = unsupported
  refreshShared = () => Promise.resolve()
  leaveAlbum = unsupported
  albumAdded() {}
  restorePhotos = unsupported
  purgePhotos = unsupported
  emptyTrash = unsupported
  retry = unsupported
  sync = () => Promise.resolve()
  onNotice(_listener: (notice: StoreNotice) => void) {
    return () => {}
  }
  onStorageChange(_listener: () => void) {
    return () => {}
  }
  start() {}
  dispose() {}
}
