import type { DateEdit } from '../dates/edit'
import type { LocationEdit } from '../locations/api'
import type { ServerFilter, SortKey } from '../filters/model'
import type { ResultsLoader } from '../ml/results'
import type { SearchAnswer } from '../ml/types'
import type { TimelineFilter, TimelineIndexLoader } from '../timeline/indexLoader'
import type { AlbumSummary, Photo, View } from '../types'

/**
 * What a library page shows: a view, the album (its id) inside the Albums view, and the search text; on the timeline
 * also the filter bar's fields and the order (OP-037). The paged lists (the Trash, a server without the index, the
 * browser-only library) use only the first three.
 */
export type LibraryQuery = { view: View; album: string | null; query: string; filter?: ServerFilter; sort?: SortKey }

export type ListState = {
  /** The photos to show, in order. On a server, the pages loaded so far. */
  photos: Photo[]
  /** More pages exist (server only). */
  hasMore: boolean
  /** Nothing to show yet because the first page is on its way. */
  loading: boolean
  /** The list could not be loaded; `retry` by calling `open` again. */
  error: boolean
  /** How many photos the list has in all, when known (else the loaded count is the best there is). */
  total: number | null
}

/** What a date correction did: files changed, and photos that could not take it (no date yet, zone unknown...). */
export type DateOutcome = { changed: number; skipped: number }
/** The same for a location: photos changed, and photos that are gone or not the user's. */
export type LocationOutcome = DateOutcome

export type StoreNotice = 'favoriteFailed' | 'conflict' | 'removeFailed' | 'albumFailed' | 'retryFailed' | 'restoreFailed' | 'purgeFailed' | 'leaveFailed'

/** How far one photo is: here, on its way, not fetched (`failed`: asking again may help), gone, or never asked for. */
export type PhotoState = 'ready' | 'loading' | 'failed' | 'missing' | 'unknown'

/** The counts and the user's albums: known, on their way, or not fetched. */
export type MetaState = 'loading' | 'ready' | 'failed'

/**
 * Whether files can be stored: a bucket is connected; the owner has not connected one; or one is saved but the server
 * cannot open it with its keys.
 */
export type StorageState = 'connected' | 'not_connected' | 'unreadable'

/** The albums other people shared with the user (SHR-5). */
export type SharedAlbumsState = {
  albums: AlbumSummary[]
  /** The list has been fetched at least once. */
  loaded: boolean
  loading: boolean
  error: boolean
}

/**
 * The library behind the screens (OP-030). Two implementations: the browser-only library in localStorage
 * (`LocalLibraryStore`, the 0.1.0 behaviour) and a server's library (`ServerLibraryStore`). React reads it with
 * `useSyncExternalStore(store.subscribe, store.getVersion)`; reads (`list`, `photo`, ...) are synchronous and pure,
 * and `open`/`loadMore` start whatever loading a read needs.
 */
export interface LibraryStore {
  readonly mode: 'local' | 'server'
  subscribe(listener: () => void): () => void
  /** Changes whenever anything a read returns may have changed. */
  getVersion(): number

  list(query: LibraryQuery): ListState
  open(query: LibraryQuery): void
  loadMore(query: LibraryQuery): void
  photo(id: string): Photo | undefined
  /** Fetches a photo that is not loaded (a deep link to the viewer). */
  requestPhoto(id: string): void
  /** Whether a photo is here, on its way, gone, or could not be fetched. */
  photoState(id: string): PhotoState
  /**
   * The timeline index of a list (OP-035), kept current with the live stream; null where a list has none (the Trash,
   * the Albums overview, the browser-only library).
   */
  timeline(query: LibraryQuery): TimelineIndexLoader | null
  /**
   * Takes in what a search by description found (server): its rows join the store's, and the list follows what happens
   * to them. `key` is the request; `foundBefore` has the list again while it is among the last few looked at.
   */
  takeFound?(key: string, filter: TimelineFilter, answer: SearchAnswer): ResultsLoader
  foundBefore?(key: string): ResultsLoader | undefined
  /** Fetches the rows of photos that are not loaded (timeline tiles near the viewport, a selection before an action). */
  loadPhotos(ids: readonly string[]): Promise<void>
  albums(): AlbumSummary[]
  /** An album by id: one of the user's own, or one shared with them (server). */
  album(id: string): AlbumSummary | undefined
  /** The album's display name, or null when there is no such album. */
  albumName(id: string): string | null
  /** Albums shared with the user (server); empty in the browser-only library. */
  sharedAlbums(): SharedAlbumsState
  /** Fetches the shared albums again (the Shared page, after an invite was accepted). */
  refreshShared(): Promise<void>
  /** Leaves an album shared with the user; it disappears from Shared with me. */
  leaveAlbum(albumId: string): Promise<void>
  /** Photos went into the album outside this store (an album upload): refresh its list, count and cover. */
  albumAdded(albumId: string): void
  /**
   * Changes when the shares of one of the user's albums changed elsewhere (a live `share` event), so a list of the
   * people it is shared with can fetch again.
   */
  shareRevision(albumId: string): number
  counts(): { photos: number; favorites: number }
  /** Whether `counts` and `albums` are known yet: until then they are empty, which says nothing about the library. */
  metaState(): MetaState
  /** Asks for the counts and albums again (`metaState` was `failed`). */
  reloadMeta(): void
  /** Whether there is a bucket to upload to (server); null until known, and in the browser-only library. */
  storageState(): StorageState | null
  /** Asks again, and resolves with the answer (null when there was none). */
  refreshStorage(): Promise<StorageState | null>
  /** The browser-only library's "not saved" message; null otherwise. */
  saveError(): string | null

  /** The browser-only library's import (on a server, files go through the upload queue). */
  addPhotos(photos: Photo[]): void
  toggleFavorite(id: string): void
  removePhotos(ids: string[]): void

  /** Album editing, favorites conflicts, retries and live updates exist only on a server. */
  readonly canEditAlbums: boolean
  /** Sharing albums by email and Shared with me (SHR-5) exist only on a server. */
  readonly canShare: boolean
  addToAlbum(target: { albumId: string } | { name: string }, ids: string[]): Promise<AlbumSummary>
  /** Resolves with how many the server took out (a contributor's request skips other people's photos). */
  removeFromAlbum(albumId: string, ids: string[]): Promise<number>
  /**
   * Moves photos of an album in front of another (`null`: to the end) in its manual order (OP-041). Lists in album
   * order show it at once.
   */
  reorderAlbum(albumId: string, ids: string[], beforeId: string | null): Promise<void>
  renameAlbum(albumId: string, name: string): Promise<void>
  /** Sets the album's cover to a photo, or back to the default (the newest photo) with null. */
  setAlbumCover(albumId: string, assetId: string | null): Promise<void>
  deleteAlbum(albumId: string): Promise<void>
  /** Every photo of an album, paging through what is not loaded yet (downloading an album). */
  albumPhotos(albumId: string): Promise<Photo[]>
  /**
   * Whether trashed photos can be taken back (Undo after Move to Trash): on a server (`POST /api/assets/restore`,
   * OP-031), not in the browser-only library, which removes photos for good.
   */
  readonly canRestore: boolean
  /** Correcting dates (OP-042) exists only on a server. */
  readonly canEditDates: boolean
  /**
   * Applies a date edit to photos (one photo: `PATCH` with If-Match; several: the bulk route). The timeline moves
   * them when the change arrives. Rejects with the server's `ApiError`; on a conflict (412) the store has already
   * taken the current row.
   */
  editDates(ids: string[], edit: DateEdit): Promise<DateOutcome>
  /**
   * Sets, removes or resets where photos were taken (OP-047; with `canEditDates`), any number of them. As `editDates`;
   * photos given a location leave the lists of those without one at once.
   */
  editLocations(ids: string[], edit: LocationEdit): Promise<LocationOutcome>
  restorePhotos(ids: string[]): Promise<void>
  /** The Trash (view `trash`): how many items it holds and how long they stay; null until its first page arrived. */
  trashInfo(): { total: number | null; retentionDays: number | null }
  /** Deletes trashed photos for good. They leave the list at once; a failure puts them back and says so. */
  purgePhotos(ids: string[]): Promise<void>
  /** Deletes the whole Trash for good (the list empties at once). */
  emptyTrash(): Promise<void>
  retry(id: string): Promise<void>
  /** Pulls changes now (an upload finished, the tab came back). */
  sync(): Promise<void>
  /**
   * Called when something that changes the bytes stored may have happened (photos trashed, restored or purged, a sync
   * brought changes), so the storage meter can refresh. Not called for every favorite.
   */
  onStorageChange(listener: () => void): () => void
  /** Called with a notice key for the toast (a write failed or met a conflict). */
  onNotice(listener: (notice: StoreNotice) => void): () => void
  /** Starts loading and live updates; `dispose` stops them (both may run more than once). */
  start(): void
  dispose(): void
}
