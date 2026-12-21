import type { AlbumSummary, Photo, View } from '../types'

/** What a library page shows: a view, the album (its id) inside the Albums view, and the search text. */
export type LibraryQuery = { view: View; album: string | null; query: string }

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

export type StoreNotice = 'favoriteFailed' | 'conflict' | 'removeFailed' | 'albumFailed' | 'retryFailed' | 'restoreFailed' | 'purgeFailed'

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
  albums(): AlbumSummary[]
  /** The album's display name, or null when there is no such album. */
  albumName(id: string): string | null
  counts(): { photos: number; favorites: number }
  /** The browser-only library's "not saved" message; null otherwise. */
  saveError(): string | null

  /** The browser-only library's import (on a server, files go through the upload queue). */
  addPhotos(photos: Photo[]): void
  toggleFavorite(id: string): void
  removePhotos(ids: string[]): void

  /** Album editing, favorites conflicts, retries and live updates exist only on a server. */
  readonly canEditAlbums: boolean
  addToAlbum(target: { albumId: string } | { name: string }, ids: string[]): Promise<AlbumSummary>
  removeFromAlbum(albumId: string, ids: string[]): Promise<void>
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
