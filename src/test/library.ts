import { vi } from 'vitest'
import { ApiError } from '../api/http'
import { previewEdit, type DateEdit } from '../dates/edit'
import type { LocationEdit } from '../locations/api'
import type { TimelineFilter } from '../timeline/indexLoader'
import type { AlbumRow, AssetRow, Changes, LibraryApi, PageQuery, TrashRow } from '../store/api'

/** A valid ThumbHash (a flat orange 4x3 image), base64. */
export const THUMBHASH = 'IosCBYBoZluJiIiEd5iIgFiMoLUH'

let counter = 0

/** A list row; ids sort with the date so tests read naturally. */
export function row(over: Partial<AssetRow> & { id?: string } = {}): AssetRow {
  const n = ++counter
  const id = over.id ?? `a${String(n).padStart(4, '0')}`
  const local = over.takenAt?.local ?? `2024-01-${String((n % 28) + 1).padStart(2, '0')}T12:00:00`
  return {
    id,
    kind: 'photo',
    mime: 'image/jpeg',
    fileName: `${id}.jpg`,
    isRaw: false,
    pair: null,
    takenAt: { local, tzOffsetMin: 0, source: 'exif' },
    sortKey: over.sortKey ?? `${local}.000000`,
    uploadedAt: '2024-02-01T00:00:00Z',
    width: 400,
    height: 300,
    durationMs: null,
    thumbhash: THUMBHASH,
    color: '#cc8844',
    favorite: false,
    rev: 1,
    previewStatus: 'ready',
    previewError: null,
    videoStatus: null,
    variants: { original: 'o1', thumb: 't1', preview: 'p1' },
    mine: true,
    ownerName: null,
    ...over,
  }
}

const order = (a: AssetRow, b: AssetRow) =>
  a.sortKey !== b.sortKey ? (a.sortKey < b.sortKey ? 1 : -1) : a.id < b.id ? 1 : a.id > b.id ? -1 : 0

/**
 * An in-memory server library behind `LibraryApi`: keyset pages, a change log with tombstones, favorites with
 * revisions, albums. Every method is a spy.
 */
export function fakeLibrary(initial: AssetRow[] = []) {
  const rows = new Map(initial.map((r) => [r.id, r]))
  const trashed = new Map<string, AssetRow>()
  /** Days left shown for a trashed row (default 30). */
  const daysLeft = new Map<string, number>()
  const retentionDays = 30
  const albums = new Map<string, { row: AlbumRow; members: Set<string> }>()
  /** Albums other people shared with this user (SHR-5), with their photos. */
  const shared = new Map<string, { row: AlbumRow; rows: AssetRow[] }>()
  let seq = 0
  const log: Array<{ seq: number; kind: 'asset' | 'album'; id: string }> = []
  const touch = (kind: 'asset' | 'album', id: string) => log.push({ seq: ++seq, kind, id })

  const filtered = (q: PageQuery) =>
    (q.albumId && shared.has(q.albumId) ? shared.get(q.albumId)!.rows : [...rows.values()])
      .filter((r) => (!q.favorite || r.favorite) && (!q.albumId || shared.has(q.albumId) || albums.get(q.albumId)?.members.has(r.id)))
      .filter((r) => !q.q || r.fileName.toLowerCase().includes(q.q.toLowerCase()))
      .sort(order)

  /** One photo's date after an edit, as the server would store it; null when it cannot take the edit. */
  const redated = (r: AssetRow, edit: DateEdit): AssetRow | null => {
    const result = previewEdit(r.takenAt, edit, r.takenAtOriginal)
    if (!result.ok) return null
    if (edit.mode === 'revert') {
      if (r.takenAt.source !== 'user') return r
      const original = r.takenAtOriginal!
      return { ...r, takenAt: { local: original.local, tzOffsetMin: original.tzOffsetMin, source: original.source }, takenAtOriginal: null, sortKey: `${original.local}.000000`, rev: r.rev + 1 }
    }
    const original = r.takenAt.source === 'user' ? (r.takenAtOriginal ?? null) : r.takenAt
    return { ...r, takenAt: { local: result.local, tzOffsetMin: result.tzOffsetMin, source: 'user' }, takenAtOriginal: original, sortKey: `${result.local}.000000`, rev: r.rev + 1 }
  }

  const albumRow = (id: string): AlbumRow => {
    const a = albums.get(id)!
    return { ...a.row, count: [...a.members].filter((m) => rows.has(m)).length }
  }

  const api = {
    summary: vi.fn(async () => ({
      assets: rows.size,
      favorites: [...rows.values()].filter((r) => r.favorite).length,
      albums: albums.size,
      syncToken: String(seq),
    })),
    page: vi.fn(async (q: PageQuery) => {
      const all = filtered(q)
      const start = q.cursor ? all.findIndex((r) => r.id === q.cursor) + 1 : 0
      const limit = q.limit ?? 100
      const items = all.slice(start, start + limit)
      const more = start + limit < all.length
      return { items, nextCursor: more ? items[items.length - 1]!.id : null, syncToken: String(seq) }
    }),
    changes: vi.fn(async (since: string): Promise<Changes> => {
      const after = log.filter((c) => c.seq > Number(since))
      const assetIds = new Set(after.filter((c) => c.kind === 'asset').map((c) => c.id))
      const albumIds = new Set(after.filter((c) => c.kind === 'album').map((c) => c.id))
      return {
        assets: [...assetIds].filter((id) => rows.has(id)).map((id) => rows.get(id)!),
        removedAssets: [...assetIds].filter((id) => !rows.has(id)),
        albums: [...albumIds].filter((id) => albums.has(id)).map(albumRow),
        removedAlbums: [...albumIds].filter((id) => !albums.has(id)),
        next: String(seq),
        more: false,
      }
    }),
    firstRows: vi.fn(async (f: TimelineFilter) => ({
      items: filtered({ favorite: f.favorite, albumId: f.albumId, q: f.q ?? '' }).slice(0, 150),
      syncToken: String(seq),
    })),
    rows: vi.fn(async (ids: string[]) => ({
      items: ids.filter((id) => rows.has(id)).map((id) => rows.get(id)!),
      missing: ids.filter((id) => !rows.has(id)),
    })),
    asset: vi.fn(async (id: string) => {
      const r = rows.get(id)
      if (!r) throw new ApiError({ status: 404, code: 'not_found', message: 'Not found.' })
      return r
    }),
    setFavorite: vi.fn(async (id: string, favorite: boolean, rev?: number) => {
      const r = rows.get(id)
      if (!r) throw new ApiError({ status: 404, code: 'not_found', message: 'Not found.' })
      if (rev !== undefined && rev !== r.rev) throw new ApiError({ status: 412, code: 'conflict', message: 'Changed.', detail: { asset: r } })
      const next = { ...r, favorite, rev: r.favorite === favorite ? r.rev : r.rev + 1 }
      rows.set(id, next)
      touch('asset', id)
      return next
    }),
    setDate: vi.fn(async (id: string, edit: Extract<DateEdit, { mode: 'set' | 'revert' }>, rev?: number) => {
      const r = rows.get(id)
      if (!r) throw new ApiError({ status: 404, code: 'not_found', message: 'Not found.' })
      if (rev !== undefined && rev !== r.rev) throw new ApiError({ status: 412, code: 'conflict', message: 'Changed.', detail: { asset: r } })
      const next = redated(r, edit)
      if (!next) throw new ApiError({ status: 409, code: 'no_original', message: 'No original.' })
      rows.set(id, next)
      touch('asset', id)
      return next
    }),
    editDates: vi.fn(async (ids: string[], edit: DateEdit) => {
      let count = 0
      const skipped: Array<{ id: string; reason: string }> = []
      for (const id of ids) {
        const r = rows.get(id)
        const next = r ? redated(r, edit) : null
        if (!r || !next) {
          skipped.push({ id, reason: r ? 'no_date' : 'not_found' })
          continue
        }
        rows.set(id, next)
        touch('asset', id)
        count++
      }
      return { count, skipped, syncToken: String(seq) }
    }),
    // No photo here has a location in its file, so removing and resetting are the same.
    setLocation: vi.fn(async (id: string, edit: LocationEdit, rev?: number) => {
      const r = rows.get(id)
      if (!r) throw new ApiError({ status: 404, code: 'not_found', message: 'Not found.' })
      if (rev !== undefined && rev !== r.rev) throw new ApiError({ status: 412, code: 'conflict', message: 'Changed.', detail: { asset: r } })
      const next = { ...r, location: edit.mode === 'set' ? { lat: edit.lat, lon: edit.lon } : null, rev: r.rev + 1 }
      rows.set(id, next)
      touch('asset', id)
      return next
    }),
    editLocations: vi.fn(async (ids: string[], edit: LocationEdit) => {
      const found = ids.filter((id) => rows.has(id))
      for (const id of found) {
        const r = rows.get(id)!
        rows.set(id, { ...r, location: edit.mode === 'set' ? { lat: edit.lat, lon: edit.lon } : null, rev: r.rev + 1 })
        touch('asset', id)
      }
      return { count: found.length, skipped: ids.filter((id) => !rows.has(id)).map((id) => ({ id, reason: 'not_found' })), syncToken: String(seq) }
    }),
    trash: vi.fn(async (ids: string[]) => {
      for (const id of ids) {
        const r = rows.get(id)
        if (r) trashed.set(id, r)
        rows.delete(id)
        touch('asset', id)
      }
      return ids.length
    }),
    restore: vi.fn(async (ids: string[]) => {
      let count = 0
      for (const id of ids) {
        const r = trashed.get(id)
        if (!r) continue
        trashed.delete(id)
        rows.set(id, { ...r, rev: r.rev + 1 })
        touch('asset', id)
        count++
      }
      return count
    }),
    trashPage: vi.fn(async ({ cursor = null, limit = 100 }: { cursor?: string | null; limit?: number }) => {
      // Newest trashed first: the map keeps the order rows were trashed in.
      const all = [...trashed.values()].reverse()
      const start = cursor ? all.findIndex((r) => r.id === cursor) + 1 : 0
      const slice = all.slice(start, start + limit)
      const items: TrashRow[] = slice.map((r) => ({
        ...r,
        trashedAt: '2024-05-01T00:00:00Z',
        purgeAt: '2024-05-31T00:00:00Z',
        daysRemaining: daysLeft.get(r.id) ?? retentionDays,
      }))
      return { items, nextCursor: start + limit < all.length ? slice[slice.length - 1]!.id : null, total: all.length, retentionDays }
    }),
    purge: vi.fn(async (ids: string[]) => {
      let count = 0
      for (const id of ids) {
        if (!trashed.delete(id)) continue
        touch('asset', id)
        count++
      }
      return count
    }),
    emptyTrash: vi.fn(async () => {
      const ids = [...trashed.keys()]
      trashed.clear()
      for (const id of ids) touch('asset', id)
      return ids.length
    }),
    retry: vi.fn(async (id: string) => {
      const next = { ...rows.get(id)!, previewStatus: 'pending' as const, previewError: null }
      rows.set(id, next)
      return next
    }),
    albums: vi.fn(async () => [...albums.keys()].map(albumRow)),
    createAlbum: vi.fn(async (name: string, assetIds: string[]) => {
      const id = `al${albums.size + 1}`
      const now = '2024-03-01T00:00:00Z'
      albums.set(id, {
        row: { id, name, count: 0, cover: null, coverAssetId: null, createdAt: now, updatedAt: now },
        members: new Set(assetIds),
      })
      touch('album', id)
      return albumRow(id)
    }),
    renameAlbum: vi.fn(async (id: string, name: string) => {
      albums.get(id)!.row.name = name
      touch('album', id)
      return albumRow(id)
    }),
    setAlbumCover: vi.fn(async (id: string, assetId: string | null) => {
      const a = albums.get(id)!
      a.row.coverAssetId = assetId
      a.row.cover = assetId ? { assetId, thumb: rows.get(assetId)?.variants.thumb ?? null } : null
      touch('album', id)
      return albumRow(id)
    }),
    deleteAlbum: vi.fn(async (id: string) => {
      albums.delete(id)
      touch('album', id)
    }),
    addToAlbum: vi.fn(async (id: string, assetIds: string[]) => {
      const members = albums.get(id)!.members
      const before = members.size
      for (const a of assetIds) members.add(a)
      touch('album', id)
      return members.size - before
    }),
    removeFromAlbum: vi.fn(async (id: string, assetIds: string[]) => {
      const members = albums.get(id)!.members
      for (const a of assetIds) members.delete(a)
      touch('album', id)
      return assetIds.length
    }),
    reorderAlbum: vi.fn(async (id: string, assetIds: string[], _beforeId: string | null) => {
      touch('album', id)
      return assetIds.length
    }),
    album: vi.fn(async (id: string) => {
      const s = shared.get(id)
      if (s) return { ...s.row, count: s.rows.length }
      if (!albums.has(id)) throw new ApiError({ status: 404, code: 'not_found', message: 'Not found.' })
      return albumRow(id)
    }),
    sharedAlbums: vi.fn(async () => [...shared.values()].map((s) => ({ ...s.row, count: s.rows.length }))),
    leaveAlbum: vi.fn(async (id: string) => {
      shared.delete(id)
    }),
  } satisfies LibraryApi

  return {
    api,
    rows,
    trashed,
    daysLeft,
    albums,
    shared,
    /** Someone shares an album with this user. */
    share(id: string, name: string, role: 'viewer' | 'contributor', albumRows: AssetRow[] = [], ownerName = 'Olive') {
      const now = '2024-03-01T00:00:00Z'
      shared.set(id, {
        row: { id, name, count: albumRows.length, cover: null, coverAssetId: null, createdAt: now, updatedAt: now, role, ownerName, sharedWith: null, sharedAt: now },
        rows: albumRows,
      })
    },
    /** Server-side changes (another device, an upload finishing). */
    upsert(r: AssetRow) {
      rows.set(r.id, r)
      touch('asset', r.id)
    },
    remove(id: string) {
      rows.delete(id)
      touch('asset', id)
    },
  }
}

/** Lets queued promise callbacks run. */
export const flush = async (times = 5) => {
  for (let i = 0; i < times; i++) await Promise.resolve()
}
