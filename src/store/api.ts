/**
 * The library API on an OpenPhotos server (server/README.md, "Library API"). `LibraryApi` is the seam the
 * server-backed store talks through, so tests can pass a fake.
 */
import { apiRequest, getJson, postJson } from '../api/http'
import { toRequest, type DateEdit } from '../dates/edit'
import type { LocationEdit } from '../locations/api'
import { fetchRows, filterBody, type TimelineFilter } from '../timeline/indexLoader'
import type { AlbumRole } from '../types'
import type { StorageState } from './types'

export type AssetRow = {
  id: string
  kind: 'photo' | 'video'
  mime: string
  fileName: string
  isRaw: boolean
  /** The other file of a RAW+JPEG pair; the listing shows the pair once, as the JPEG. */
  pair: { id: string; fileName: string; mime: string; isRaw: boolean; original: string | null } | null
  takenAt: { local: string | null; tzOffsetMin: number | null; source: string | null }
  /** Only on a row whose date was edited: what the file said, for "Revert to original date". */
  takenAtOriginal?: { local: string | null; tzOffsetMin: number | null; source: string | null } | null
  sortKey: string
  uploadedAt: string
  width: number | null
  height: number | null
  durationMs: number | null
  thumbhash: string | null
  color: string | null
  favorite: boolean
  rev: number
  previewStatus: 'pending' | 'ready' | 'failed' | 'unsupported'
  previewError: string | null
  videoStatus: 'pending' | 'ready' | 'failed' | null
  /** Variant name -> version. */
  variants: Record<string, string>
  /** False for another person's photo in a shared album; `ownerName` is then who it belongs to. Absent from an older server: mine. */
  mine?: boolean
  ownerName?: string | null
  /** Where it was taken (OP-045, the map); null without GPS, and never on another person's file. Absent from an older server. */
  location?: { lat: number; lon: number } | null
  /** The original file's size, and the camera that took it (the list view). Absent from an older server. */
  bytes?: number
  cameraMake?: string | null
  cameraModel?: string | null
}

/** A row of the Trash: a library row plus when it was trashed, when it is purged and the whole days left. */
export type TrashRow = AssetRow & { trashedAt: string; purgeAt: string; daysRemaining: number }

export type TrashPage = { items: TrashRow[]; nextCursor: string | null; total: number; retentionDays: number }

export type AssetPage = { items: AssetRow[]; nextCursor: string | null; syncToken: string }

export type AlbumRow = {
  id: string
  name: string
  count: number
  cover: { assetId: string; thumb: string | null } | null
  coverAssetId: string | null
  createdAt: string
  updatedAt: string
  /** The signed-in user's relation to the album (SHR-5): its owner, or the role of their share. */
  role?: AlbumRole
  /** Recipients: the owner's display name. */
  ownerName?: string | null
  /** The owner: how many people it is shared with, pending invites included. */
  sharedWith?: number | null
  /** Recipients: when the share became active. */
  sharedAt?: string | null
}

export type Changes = {
  assets: AssetRow[]
  removedAssets: string[]
  albums: AlbumRow[]
  removedAlbums: string[]
  next: string
  more: boolean
}

/** The answer of `POST /api/assets/dates`: files changed, and the photos that could not take the edit, with why. */
export type DatesResult = { count: number; skipped: Array<{ id: string; reason: string }>; syncToken: string }

export type LibrarySummary = {
  assets: number
  favorites: number
  albums: number
  syncToken: string
  /** Whether uploads have a bucket to go to. Older servers do not say. */
  storage?: StorageState
}

export type PageQuery = { favorite?: boolean; albumId?: string | null; q?: string; cursor?: string | null; limit?: number; /** Without the photos of others in the shared library. */ mine?: boolean }

export interface LibraryApi {
  summary(): Promise<LibrarySummary>
  page(query: PageQuery): Promise<AssetPage>
  changes(since: string): Promise<Changes>
  asset(id: string): Promise<AssetRow>
  /** Rows for ids, in the order asked (`POST /api/assets/rows`, 500 a request): the timeline's tiles near the viewport. */
  rows(ids: string[]): Promise<{ items: AssetRow[]; missing: string[] }>
  /** The first rows of a timeline, asked for together with its index (`POST /api/assets/query`). */
  firstRows(filter: TimelineFilter): Promise<{ items: AssetRow[]; syncToken: string }>
  /** Rejects with an `ApiError` (status 412, `detail.asset` the current row) when `rev` is stale. */
  setFavorite(id: string, favorite: boolean, rev?: number): Promise<AssetRow>
  /** `PATCH /api/assets/{id}`: sets the capture date (`set`) or restores the extracted one (`revert`), with If-Match on `rev`. 412 carries the current row. */
  setDate(id: string, edit: Extract<DateEdit, { mode: 'set' | 'revert' }>, rev?: number): Promise<AssetRow>
  /** `POST /api/assets/dates`: up to 1000 photos at once. */
  editDates(ids: string[], edit: DateEdit): Promise<DatesResult>
  /** `PATCH /api/assets/{id}/location` with If-Match on `rev`; 412 carries the current row. */
  setLocation(id: string, edit: LocationEdit, rev?: number): Promise<AssetRow>
  /** `POST /api/assets/location`: up to 1000 photos at once; `count` photos changed. */
  editLocations(ids: string[], edit: LocationEdit): Promise<DatesResult>
  trash(ids: string[]): Promise<number>
  /** Takes photos back out of the trash (OP-031), with the other file of each RAW+JPEG pair; files restored. */
  restore(ids: string[]): Promise<number>
  /** The Trash, newest trashed first (OP-031). */
  trashPage(query: { cursor?: string | null; limit?: number }): Promise<TrashPage>
  /** Deletes trashed photos for good (the server answers 202 and does the work in the background); files marked. */
  purge(ids: string[]): Promise<number>
  /** Deletes the whole trash for good (202); files marked. */
  emptyTrash(): Promise<number>
  retry(id: string): Promise<AssetRow>
  albums(): Promise<AlbumRow[]>
  createAlbum(name: string, assetIds: string[]): Promise<AlbumRow>
  renameAlbum(id: string, name: string): Promise<AlbumRow>
  /** A chosen cover, or null for the default (the newest photo). */
  setAlbumCover(id: string, assetId: string | null): Promise<AlbumRow>
  deleteAlbum(id: string): Promise<void>
  addToAlbum(id: string, assetIds: string[]): Promise<number>
  removeFromAlbum(id: string, assetIds: string[]): Promise<number>
  /** Moves photos of an album in front of `beforeId` (null: to the end); up to 1000 at a time. */
  reorderAlbum(id: string, assetIds: string[], beforeId: string | null): Promise<number>
  /** One album, for its owner or a recipient (`role` says which). */
  album(id: string): Promise<AlbumRow>
  /** Albums other people shared with the signed-in user, newest share first (SHR-5). */
  sharedAlbums(): Promise<AlbumRow[]>
  /** Leaves an album shared with the user. */
  leaveAlbum(id: string): Promise<void>
}

export const PAGE_SIZE = 100
/** What a large screen shows of a timeline at first, and a screen more. */
export const FIRST_ROWS = 150

export const fetchFirstRows = (filter: TimelineFilter, options: { signal?: AbortSignal; emit?: boolean } = {}) =>
  postJson<AssetPage>('/api/assets/query', { ...filterBody(filter), limit: FIRST_ROWS }, options)

const enc = encodeURIComponent

export function createLibraryApi(): LibraryApi {
  return {
    summary: () => getJson<LibrarySummary>('/api/library'),
    page({ favorite = false, albumId = null, q = '', cursor = null, limit = PAGE_SIZE, mine = false }) {
      if (q) {
        // Search text travels in the body, not the URL (it would end up in proxy logs).
        return postJson<AssetPage>('/api/assets/query', { favorite, albumId, q, cursor, limit, ...(mine && { mine }) })
      }
      const params = new URLSearchParams({ limit: String(limit) })
      if (favorite) params.set('favorite', 'true')
      if (albumId) params.set('album', albumId)
      if (cursor) params.set('cursor', cursor)
      if (mine) params.set('mine', 'true')
      return getJson<AssetPage>(`/api/assets?${params}`)
    },
    changes: (since) => getJson<Changes>(`/api/changes?since=${enc(since)}`),
    asset: (id) => getJson<{ row: AssetRow }>(`/api/assets/${enc(id)}`).then((d) => d.row),
    rows: (ids) => fetchRows(ids),
    firstRows: (filter) => fetchFirstRows(filter),
    setFavorite: (id, favorite, rev) =>
      apiRequest<AssetRow>(`/api/assets/${enc(id)}/favorite`, {
        method: favorite ? 'PUT' : 'DELETE',
        headers: rev === undefined ? undefined : { 'If-Match': `"${rev}"` },
      }).then((r) => r.data),
    setDate: (id, edit, rev) =>
      apiRequest<AssetRow>(`/api/assets/${enc(id)}`, {
        method: 'PATCH',
        json: { takenAt: edit.mode === 'revert' ? null : { local: edit.local, ...(edit.timeZone ? { timeZone: edit.timeZone } : {}) } },
        headers: rev === undefined ? undefined : { 'If-Match': `"${rev}"` },
      }).then((r) => r.data),
    editDates: (ids, edit) => postJson<DatesResult>('/api/assets/dates', { assetIds: ids, ...toRequest(edit) }),
    setLocation: (id, edit, rev) =>
      apiRequest<AssetRow>(`/api/assets/${enc(id)}/location`, {
        method: 'PATCH',
        json: edit,
        headers: rev === undefined ? undefined : { 'If-Match': `"${rev}"` },
      }).then((r) => r.data),
    editLocations: (ids, edit) => postJson<DatesResult>('/api/assets/location', { assetIds: ids, ...edit }),
    trash: (ids) => postJson<{ count: number }>('/api/assets/trash', { assetIds: ids }).then((d) => d.count),
    restore: (ids) => postJson<{ count: number }>('/api/assets/restore', { assetIds: ids }).then((d) => d.count),
    trashPage({ cursor = null, limit = PAGE_SIZE }) {
      const params = new URLSearchParams({ limit: String(limit) })
      if (cursor) params.set('cursor', cursor)
      return getJson<TrashPage>(`/api/trash?${params}`)
    },
    purge: (ids) => postJson<{ count: number }>('/api/trash/purge', { assetIds: ids }).then((d) => d.count),
    emptyTrash: () => postJson<{ count: number }>('/api/trash/empty').then((d) => d.count),
    retry: (id) => postJson<AssetRow>(`/api/assets/${enc(id)}/retry`),
    albums: () => getJson<AlbumRow[]>('/api/albums'),
    createAlbum: (name, assetIds) => postJson<AlbumRow>('/api/albums', { name, assetIds }),
    renameAlbum: (id, name) => apiRequest<AlbumRow>(`/api/albums/${enc(id)}`, { method: 'PATCH', json: { name } }).then((r) => r.data),
    setAlbumCover: (id, assetId) =>
      apiRequest<AlbumRow>(`/api/albums/${enc(id)}`, { method: 'PATCH', json: { coverAssetId: assetId } }).then((r) => r.data),
    deleteAlbum: (id) => apiRequest(`/api/albums/${enc(id)}`, { method: 'DELETE' }).then(() => undefined),
    addToAlbum: async (id, assetIds) => {
      let count = 0
      for (let at = 0; at < assetIds.length || at === 0; at += 1000) {
        count += (await postJson<{ count: number }>(`/api/albums/${enc(id)}/assets`, { assetIds: assetIds.slice(at, at + 1000) })).count
      }
      return count
    },
    reorderAlbum: (id, assetIds, beforeId) => postJson<{ count: number }>(`/api/albums/${enc(id)}/order`, { assetIds, beforeId }).then((d) => d.count),
    removeFromAlbum: (id, assetIds) =>
      postJson<{ count: number }>(`/api/albums/${enc(id)}/assets/remove`, { assetIds }).then((d) => d.count),
    album: (id) => getJson<AlbumRow>(`/api/albums/${enc(id)}`),
    sharedAlbums: () => getJson<AlbumRow[]>('/api/shared-albums'),
    leaveAlbum: (id) => apiRequest(`/api/shared-albums/${enc(id)}`, { method: 'DELETE' }).then(() => undefined),
  }
}
