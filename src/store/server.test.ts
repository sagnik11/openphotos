import { afterEach, describe, expect, it, vi } from 'vitest'
import { fakeLibrary, flush, row } from '../test/library'
import { uuidFrom } from '../test/timeline'
import { encodeIndex, MEDIA_TYPE } from '../timeline/format'
import { entryFromRow } from '../timeline/indexStore'
import type { AssetRow } from './api'
import type { EarlyAnswers } from './early'
import { placeholderFor, rowToPhoto } from './rows'
import { ServerLibraryStore, type EventsConnector } from './server'
import type { LibraryQuery, StoreNotice } from './types'

const timeline: LibraryQuery = { view: 'photos', album: null, query: '' }
const favorites: LibraryQuery = { view: 'favorites', album: null, query: '' }

/** n rows, newest first by sort key. */
const rows = (n: number) =>
  Array.from({ length: n }, (_, i) => row({ id: `a${String(i).padStart(4, '0')}`, sortKey: `2024-01-01T00:00:00.${String(i).padStart(6, '0')}` }))

function liveConnector() {
  const handlers: Partial<Parameters<EventsConnector>[0]> = {}
  const close = vi.fn()
  const connector: EventsConnector = (h) => {
    Object.assign(handlers, h)
    return close
  }
  return { connector, handlers, close }
}

let stores: ServerLibraryStore[] = []
function makeStore(lib: ReturnType<typeof fakeLibrary>, events: EventsConnector | null = null) {
  const store = new ServerLibraryStore(lib.api, { events, syncDelayMs: 0, pollMs: 1000 })
  store.start()
  stores.push(store)
  return store
}

afterEach(() => {
  for (const s of stores) s.dispose()
  stores = []
  vi.useRealTimers()
})

describe('ServerLibraryStore: pages', () => {
  it('loads the first page on open and the next on loadMore', async () => {
    const lib = fakeLibrary(rows(250))
    const store = makeStore(lib)
    expect(store.list(timeline).loading).toBe(true)
    store.open(timeline)
    await flush()
    const first = store.list(timeline)
    expect(first.photos).toHaveLength(100)
    expect(first.hasMore).toBe(true)
    expect(first.total).toBe(250)
    expect(first.photos[0]!.id).toBe('a0249')
    store.loadMore(timeline)
    store.loadMore(timeline) // ignored while a page is on its way
    await flush()
    expect(store.list(timeline).photos).toHaveLength(200)
    expect(lib.api.page).toHaveBeenCalledTimes(2)
    store.loadMore(timeline)
    await flush()
    expect(store.list(timeline).photos).toHaveLength(250)
    expect(store.list(timeline).hasMore).toBe(false)
  })

  it('keeps a read stable between changes (same object)', async () => {
    const store = makeStore(fakeLibrary(rows(3)))
    store.open(timeline)
    await flush()
    expect(store.list(timeline)).toBe(store.list(timeline))
  })

  it('reports a failed page and loads again when reopened', async () => {
    const lib = fakeLibrary(rows(3))
    lib.api.page.mockRejectedValueOnce(new Error('offline'))
    const store = makeStore(lib)
    store.open(timeline)
    await flush()
    expect(store.list(timeline)).toMatchObject({ error: true, loading: false })
    store.open(timeline)
    await flush()
    expect(store.list(timeline)).toMatchObject({ error: false })
    expect(store.list(timeline).photos).toHaveLength(3)
  })

  it('searches through the body and fetches a deep-linked photo', async () => {
    const lib = fakeLibrary([row({ id: 'x1', fileName: 'Beach.JPG' }), row({ id: 'x2', fileName: 'city.jpg' })])
    const store = makeStore(lib)
    const q: LibraryQuery = { view: 'photos', album: null, query: 'beach' }
    store.open(q)
    await flush()
    expect(store.list(q).photos.map((p) => p.id)).toEqual(['x1'])
    expect(lib.api.page).toHaveBeenLastCalledWith(expect.objectContaining({ q: 'beach' }))
    expect(store.photo('x2')).toBeUndefined()
    store.requestPhoto('x2')
    await flush()
    expect(store.photo('x2')?.name).toBe('city')
  })
})

describe('ServerLibraryStore: sync and live updates', () => {
  it('puts a new upload in place when the live stream says something changed', async () => {
    const lib = fakeLibrary(rows(3))
    const live = liveConnector()
    const store = makeStore(lib, live.connector)
    store.open(timeline)
    await flush()
    lib.upsert(row({ id: 'new', sortKey: '2030-01-01T00:00:00.000000' }))
    lib.upsert(row({ id: 'mid', sortKey: '2024-01-01T00:00:00.000001' }))
    vi.useFakeTimers()
    live.handlers.onChange!()
    await vi.runAllTimersAsync()
    expect(store.list(timeline).photos.map((p) => p.id)).toEqual(['new', 'a0002', 'mid', 'a0001', 'a0000']) // a tie on the key: the larger id first
    expect(store.counts().photos).toBe(5)
  })

  it('drops deleted photos (tombstones) and updates changed ones everywhere', async () => {
    const lib = fakeLibrary(rows(3))
    const store = makeStore(lib)
    store.open(timeline)
    store.open(favorites)
    await flush()
    lib.remove('a0001')
    lib.upsert({ ...lib.rows.get('a0000')!, favorite: true, rev: 2 })
    await store.sync()
    expect(store.list(timeline).photos.map((p) => p.id)).toEqual(['a0002', 'a0000'])
    expect(store.list(favorites).photos.map((p) => p.id)).toEqual(['a0000'])
    expect(store.photo('a0001')).toBeUndefined()
  })

  it('does not insert past the loaded part of an incomplete list (a later page brings it)', async () => {
    const lib = fakeLibrary(rows(150))
    const store = makeStore(lib)
    store.open(timeline)
    await flush()
    lib.upsert(row({ id: 'old', sortKey: '1990-01-01T00:00:00.000000' }))
    await store.sync()
    expect(store.list(timeline).photos.map((p) => p.id)).not.toContain('old')
    store.loadMore(timeline)
    await flush()
    expect(store.list(timeline).photos.at(-1)!.id).toBe('old')
  })

  it('starts over when the server says the sync token is no good (410)', async () => {
    const lib = fakeLibrary(rows(2))
    const store = makeStore(lib)
    store.open(timeline)
    await flush()
    const { ApiError } = await import('../api/http')
    lib.api.changes.mockRejectedValueOnce(new ApiError({ status: 410, code: 'sync_reset' }))
    lib.upsert(row({ id: 'z', sortKey: '2031-01-01T00:00:00.000000' }))
    await store.sync()
    await flush(10)
    expect(store.list(timeline).photos.map((p) => p.id)).toEqual(['z', 'a0001', 'a0000'])
  })

  it('polls the change feed when the live stream is not available, and stops once it connects', async () => {
    vi.useFakeTimers()
    const lib = fakeLibrary(rows(1))
    const live = liveConnector()
    makeStore(lib, live.connector)
    await vi.advanceTimersByTimeAsync(0)
    live.handlers.onFail!()
    lib.api.changes.mockClear()
    await vi.advanceTimersByTimeAsync(3000)
    expect(lib.api.changes).toHaveBeenCalledTimes(3)
    live.handlers.onOpen!()
    await vi.advanceTimersByTimeAsync(0)
    lib.api.changes.mockClear()
    await vi.advanceTimersByTimeAsync(5000)
    expect(lib.api.changes).not.toHaveBeenCalled()
  })

  it('closes the stream on dispose', () => {
    const live = liveConnector()
    const store = makeStore(fakeLibrary(), live.connector)
    store.dispose()
    expect(live.close).toHaveBeenCalled()
  })
})

describe('ServerLibraryStore: writes', () => {
  it('shows a favorite at once and sends it with If-Match', async () => {
    const lib = fakeLibrary(rows(2))
    const store = makeStore(lib)
    store.open(timeline)
    store.open(favorites)
    await flush()
    store.toggleFavorite('a0000')
    expect(store.photo('a0000')!.favorite).toBe(true)
    expect(store.list(favorites).photos.map((p) => p.id)).toEqual(['a0000'])
    await flush()
    expect(lib.api.setFavorite).toHaveBeenCalledWith('a0000', true, 1)
    expect(store.photo('a0000')!.server!.rev).toBe(2)
  })

  it('takes the server row on a conflict and says so', async () => {
    const lib = fakeLibrary(rows(1))
    const store = makeStore(lib)
    const notices: StoreNotice[] = []
    store.onNotice((n) => notices.push(n))
    store.open(timeline)
    await flush()
    lib.rows.set('a0000', { ...lib.rows.get('a0000')!, caption: 'x', rev: 5, favorite: true } as never)
    store.toggleFavorite('a0000')
    await flush(10)
    expect(notices).toEqual(['conflict'])
    expect(store.photo('a0000')!.favorite).toBe(true)
    expect(store.photo('a0000')!.server!.rev).toBe(5)
  })

  it('puts the old state back when the write fails', async () => {
    const lib = fakeLibrary(rows(1))
    lib.api.setFavorite.mockRejectedValueOnce(new Error('offline'))
    const store = makeStore(lib)
    const notices: StoreNotice[] = []
    store.onNotice((n) => notices.push(n))
    store.open(timeline)
    await flush()
    store.toggleFavorite('a0000')
    await flush(10)
    expect(store.photo('a0000')!.favorite).toBe(false)
    expect(notices).toEqual(['favoriteFailed'])
  })

  it('sends quick toggles one after another, each with the latest revision', async () => {
    const lib = fakeLibrary(rows(1))
    const store = makeStore(lib)
    store.open(timeline)
    await flush()
    store.toggleFavorite('a0000')
    store.toggleFavorite('a0000')
    await flush(20)
    expect(lib.api.setFavorite.mock.calls).toEqual([
      ['a0000', true, 1],
      ['a0000', false, 2],
    ])
    expect(store.photo('a0000')!.favorite).toBe(false)
  })

  it('removes photos at once and moves them to the trash', async () => {
    const lib = fakeLibrary(rows(3))
    const store = makeStore(lib)
    store.open(timeline)
    await flush()
    store.removePhotos(['a0001'])
    expect(store.list(timeline).photos.map((p) => p.id)).toEqual(['a0002', 'a0000'])
    await flush()
    expect(lib.api.trash).toHaveBeenCalledWith(['a0001'])
  })

  it('creates an album, adds to it, lists it and removes from it', async () => {
    const lib = fakeLibrary(rows(3))
    const store = makeStore(lib)
    await flush()
    const created = await store.addToAlbum({ name: 'Trip' }, ['a0000'])
    expect(store.albums().map((a) => a.name)).toEqual(['Trip'])
    const album: LibraryQuery = { view: 'albums', album: created.id, query: '' }
    store.open(album)
    await flush()
    expect(store.list(album).photos.map((p) => p.id)).toEqual(['a0000'])
    await store.addToAlbum({ albumId: created.id }, ['a0002'])
    await flush()
    expect(store.list(album).photos.map((p) => p.id)).toEqual(['a0002', 'a0000'])
    expect(store.albums()[0]!.count).toBe(2)
    await store.removeFromAlbum(created.id, ['a0000'])
    expect(store.list(album).photos.map((p) => p.id)).toEqual(['a0002'])
    await store.renameAlbum(created.id, 'Lisbon')
    expect(store.albumName(created.id)).toBe('Lisbon')
    await store.deleteAlbum(created.id)
    expect(store.albums()).toEqual([])
  })

  it('sends moves in album order one at a time, in chunks, and says when one is refused', async () => {
    const lib = fakeLibrary(rows(3))
    const store = makeStore(lib)
    await flush()
    const notices: string[] = []
    store.onNotice((n) => notices.push(n))
    let release!: () => void
    lib.api.reorderAlbum.mockImplementationOnce(() => new Promise<number>((resolve) => (release = () => resolve(1000))))
    const many = Array.from({ length: 1500 }, (_, i) => `p${i}`)
    const first = store.reorderAlbum('al1', many, 'z')
    const second = store.reorderAlbum('al1', ['q'], null)
    await flush()
    expect(lib.api.reorderAlbum).toHaveBeenCalledTimes(1)
    release()
    await Promise.all([first, second])
    expect(lib.api.reorderAlbum.mock.calls.map(([, ids, before]) => [ids.length, before])).toEqual([
      [1000, 'z'],
      [500, 'z'],
      [1, null],
    ])
    lib.api.reorderAlbum.mockRejectedValueOnce(new Error('offline'))
    await expect(store.reorderAlbum('al1', ['q'], null)).rejects.toThrow('offline')
    await flush()
    expect(notices).toEqual(['albumFailed'])
  })

  it('sets an album cover and goes back to the default with null', async () => {
    const lib = fakeLibrary(rows(3))
    const store = makeStore(lib)
    await flush()
    const created = await store.addToAlbum({ name: 'Trip' }, ['a0000', 'a0001'])
    await store.setAlbumCover(created.id, 'a0000')
    expect(lib.api.setAlbumCover).toHaveBeenCalledWith(created.id, 'a0000')
    expect(store.albums()[0]!.coverUrl).toBe('/api/assets/a0000/thumb?v=t1')
    await store.setAlbumCover(created.id, null)
    expect(store.albums()[0]!.coverUrl).toBeNull()
  })

  it('lists every photo of an album for a download, paging through what is not loaded', async () => {
    const lib = fakeLibrary(rows(5))
    const store = makeStore(lib)
    await flush()
    const created = await store.addToAlbum({ name: 'Trip' }, ['a0000', 'a0003', 'a0004'])
    lib.api.page.mockClear()
    expect((await store.albumPhotos(created.id)).map((p) => p.id)).toEqual(['a0004', 'a0003', 'a0000'])
    expect(lib.api.page).toHaveBeenCalledWith({ albumId: created.id, cursor: null, limit: 500 })
    // A complete loaded list is used as it is.
    const album: LibraryQuery = { view: 'albums', album: created.id, query: '' }
    store.open(album)
    await flush()
    lib.api.page.mockClear()
    expect(await store.albumPhotos(created.id)).toHaveLength(3)
    expect(lib.api.page).not.toHaveBeenCalled()
  })

  it('restores trashed photos (Undo) and they come back in place through the change feed', async () => {
    const lib = fakeLibrary(rows(3))
    const store = makeStore(lib)
    expect(store.canRestore).toBe(true)
    store.open(timeline)
    await flush()
    store.removePhotos(['a0001'])
    await flush()
    expect(store.list(timeline).photos.map((p) => p.id)).toEqual(['a0002', 'a0000'])
    await store.restorePhotos(['a0001'])
    expect(lib.api.restore).toHaveBeenCalledWith(['a0001'])
    expect(store.list(timeline).photos.map((p) => p.id)).toEqual(['a0002', 'a0001', 'a0000'])
  })

  it('says so when a restore fails', async () => {
    const lib = fakeLibrary(rows(2))
    const store = makeStore(lib)
    const notices: StoreNotice[] = []
    store.onNotice((n) => notices.push(n))
    lib.api.restore.mockRejectedValueOnce(new Error('offline'))
    await expect(store.restorePhotos(['a0001'])).rejects.toThrow()
    expect(notices).toEqual(['restoreFailed'])
  })
})

const trashView: LibraryQuery = { view: 'trash', album: null, query: '' }

describe('ServerLibraryStore: the Trash', () => {
  /** A library of `n` photos with the first `trashedCount` of them (oldest ids) in the trash. */
  function withTrash(n: number, trashedCount: number) {
    const lib = fakeLibrary(rows(n))
    for (let i = 0; i < trashedCount; i++) {
      const id = `a${String(i).padStart(4, '0')}`
      lib.trashed.set(id, lib.rows.get(id)!)
      lib.rows.delete(id)
    }
    return lib
  }

  it('lists the trash with days left, the total and the retention', async () => {
    const lib = withTrash(5, 3)
    lib.daysLeft.set('a0002', 4)
    const store = makeStore(lib)
    expect(store.trashInfo()).toEqual({ total: null, retentionDays: null })
    store.open(trashView)
    await flush()
    const list = store.list(trashView)
    expect(list.photos.map((p) => p.id)).toEqual(['a0002', 'a0001', 'a0000'])
    expect(list.photos[0]!.server!.trash).toMatchObject({ daysRemaining: 4 })
    expect(list.total).toBe(3)
    expect(store.trashInfo()).toEqual({ total: 3, retentionDays: 30 })
    // The library lists do not see them, and the trash is not a library list.
    store.open(timeline)
    await flush()
    expect(store.list(timeline).photos.map((p) => p.id)).toEqual(['a0004', 'a0003'])
  })

  it('pages through the trash', async () => {
    const lib = withTrash(130, 120)
    const store = makeStore(lib)
    store.open(trashView)
    await flush()
    expect(store.list(trashView).photos).toHaveLength(100)
    expect(store.list(trashView).hasMore).toBe(true)
    store.loadMore(trashView)
    await flush()
    expect(store.list(trashView).photos).toHaveLength(120)
    expect(store.list(trashView).hasMore).toBe(false)
  })

  it('restores at once, keeps the count right, and the photos return to the library through the change feed', async () => {
    const lib = withTrash(4, 3)
    const store = makeStore(lib)
    const storage = vi.fn()
    store.onStorageChange(storage)
    store.open(trashView)
    store.open(timeline)
    await flush()
    const done = store.restorePhotos(['a0001'])
    // Optimistic: gone from the trash before the server answered.
    expect(store.list(trashView).photos.map((p) => p.id)).toEqual(['a0002', 'a0000'])
    expect(store.list(trashView).total).toBe(2)
    await done
    expect(lib.api.restore).toHaveBeenCalledWith(['a0001'])
    expect(store.list(timeline).photos.map((p) => p.id)).toEqual(['a0003', 'a0001'])
    expect(store.list(trashView).photos.map((p) => p.id)).toEqual(['a0002', 'a0000'])
    expect(storage).toHaveBeenCalled()
  })

  it('purges at once and says so when the server refuses, putting the photos back', async () => {
    const lib = withTrash(3, 2)
    const store = makeStore(lib)
    const notices: StoreNotice[] = []
    store.onNotice((n) => notices.push(n))
    store.open(trashView)
    await flush()
    await store.purgePhotos(['a0001'])
    expect(lib.api.purge).toHaveBeenCalledWith(['a0001'])
    expect(store.list(trashView).photos.map((p) => p.id)).toEqual(['a0000'])
    expect(store.list(trashView).total).toBe(1)

    lib.api.purge.mockRejectedValueOnce(new Error('offline'))
    const failed = store.purgePhotos(['a0000'])
    expect(store.list(trashView).photos).toEqual([])
    await expect(failed).rejects.toThrow()
    await flush()
    expect(notices).toEqual(['purgeFailed'])
    expect(store.list(trashView).photos.map((p) => p.id)).toEqual(['a0000'])
  })

  it('empties the trash at once', async () => {
    const lib = withTrash(4, 3)
    const store = makeStore(lib)
    store.open(trashView)
    await flush()
    const done = store.emptyTrash()
    expect(store.list(trashView).photos).toEqual([])
    expect(store.list(trashView).total).toBe(0)
    await done
    expect(lib.api.emptyTrash).toHaveBeenCalledTimes(1)
    await store.sync()
    await flush()
    expect(store.list(trashView).photos).toEqual([])
  })

  it('reloads the trash when a photo is trashed (here or on another device) and when one is purged elsewhere', async () => {
    const lib = fakeLibrary(rows(3))
    const store = makeStore(lib)
    store.open(trashView)
    store.open(timeline)
    await flush()
    expect(store.list(trashView).photos).toEqual([])
    store.removePhotos(['a0001'])
    await flush()
    await store.sync()
    await flush()
    expect(store.list(trashView).photos.map((p) => p.id)).toEqual(['a0001'])
    expect(store.list(trashView).total).toBe(1)
    // Another device deletes it for good: a tombstone arrives.
    lib.trashed.delete('a0001')
    lib.remove('a0001')
    await store.sync()
    await flush()
    expect(store.list(trashView).photos).toEqual([])
  })

  it('has no trash in the browser-only library', async () => {
    const { LocalLibraryStore } = await import('./library')
    const local = new LocalLibraryStore({ load: () => [], save: () => {} })
    expect(local.list(trashView).photos).toEqual([])
    expect(local.trashInfo().total).toBeNull()
  })
})

describe('rows', () => {
  it('decodes the ThumbHash into a data URL placeholder, and null for garbage', () => {
    const url = placeholderFor(row().thumbhash)
    expect(url).toMatch(/^data:image\/png;base64,/)
    expect(placeholderFor('!!not base64')).toBeNull()
    expect(placeholderFor(null)).toBeNull()
  })

  it('uses versioned media URLs and never a cache-buster', () => {
    const photo = rowToPhoto(row({ id: 'abc', variants: { original: 'o9', thumb: 't7', preview: 'p3' } }))
    expect(photo.url).toBe('/api/assets/abc/thumb?v=t7')
    expect(photo.server!.previewUrl).toBe('/api/assets/abc/preview?v=p3')
    expect(photo.server!.originalUrl).toBe('/api/assets/abc/original?v=o9')
    expect(photo.server!.thumbSrcSet).toBeNull()
    expect(photo.server!.tilesUrl).toBeNull()
    const large = rowToPhoto(row({ id: 'abc', variants: { original: 'o9', preview: 'p3', tiles: 'z1' } }))
    expect(large.server!.tilesUrl).toBe('/api/assets/abc/tiles/manifest?v=z1')
  })

  it('uses thumb_s at 1x and thumb_m at 2x once both exist, and thumb until then', () => {
    const sized = rowToPhoto(row({ id: 'abc', variants: { original: 'o', thumb: 't', thumb_s: 's1', thumb_m: 'm1' } }))
    expect(sized.server!.thumbUrl).toBe('/api/assets/abc/thumb_s?v=s1')
    expect(sized.server!.thumbSrcSet).toBe('/api/assets/abc/thumb_s?v=s1 1x, /api/assets/abc/thumb_m?v=m1 2x')
    const small = rowToPhoto(row({ id: 'abc', variants: { original: 'o', thumb: 't', thumb_s: 's1' } }))
    expect(small.server!.thumbUrl).toBe('/api/assets/abc/thumb_s?v=s1')
    expect(small.server!.thumbSrcSet).toBeNull()
  })

  it('carries the RAW of a RAW+JPEG pair as a second download on the one JPEG tile', () => {
    const photo = rowToPhoto(
      row({
        id: 'jpg1',
        fileName: 'DSC_1.JPG',
        pair: { id: 'raw1', fileName: 'DSC_1.NEF', mime: 'image/x-nikon-nef', isRaw: true, original: 'r1' },
      }),
    )
    expect(photo.server!.pair).toEqual({
      id: 'raw1',
      fileName: 'DSC_1.NEF',
      mime: 'image/x-nikon-nef',
      isRaw: true,
      downloadUrl: '/api/assets/raw1/original?download=1',
    })
  })

  it('has no thumbnail URL while the thumbnail is being made', () => {
    const photo = rowToPhoto(row({ previewStatus: 'pending', variants: { original: 'o1' } }))
    expect(photo.server!.thumbUrl).toBeNull()
    expect(photo.server!.status).toBe('pending')
  })
})

describe('ServerLibraryStore: albums shared with the user (SHR-5)', () => {
  const sharedAlbum: LibraryQuery = { view: 'shared', album: 'sh1', query: '' }
  const wait = () => new Promise((resolve) => setTimeout(resolve, 5))

  function liveAlbums() {
    const handlers: Parameters<EventsConnector>[0] = { onChange: () => {}, onOpen: () => {}, onFail: () => {} }
    const connector: EventsConnector = (h) => {
      Object.assign(handlers, h)
      return () => {}
    }
    return { connector, handlers }
  }

  it('lists them with role and owner, and loads one through the album list', async () => {
    const lib = fakeLibrary(rows(2))
    lib.share('sh1', 'Goa trip', 'viewer', [row({ id: 'o1' }), row({ id: 'o2' })], 'Olive')
    const store = makeStore(lib)
    await flush()
    const shared = store.sharedAlbums()
    expect(shared.loaded).toBe(true)
    expect(shared.albums.map((a) => [a.id, a.name, a.role, a.ownerName, a.count])).toEqual([['sh1', 'Goa trip', 'viewer', 'Olive', 2]])
    expect(store.album('sh1')?.role).toBe('viewer')
    expect(store.albumName('sh1')).toBe('Goa trip')
    store.open(sharedAlbum)
    await flush()
    expect(store.list(sharedAlbum).photos.map((p) => p.id).sort()).toEqual(['o1', 'o2'])
    expect(store.list(sharedAlbum).total).toBe(2)
    expect(lib.api.page).toHaveBeenCalledWith(expect.objectContaining({ albumId: 'sh1' }))
  })

  it('follows album events: a new share appears, photos added reload the list, a revoke removes it', async () => {
    const lib = fakeLibrary()
    const live = liveAlbums()
    const store = makeStore(lib, live.connector)
    await flush()
    expect(store.sharedAlbums().albums).toEqual([])

    lib.share('sh1', 'Goa', 'contributor', [row({ id: 'o1' })])
    live.handlers.onAlbum!({ album: 'sh1', entity: 'share', id: 's1', op: 'upsert' })
    await wait()
    expect(store.sharedAlbums().albums.map((a) => a.id)).toEqual(['sh1'])
    store.open(sharedAlbum)
    await flush()
    expect(store.list(sharedAlbum).photos).toHaveLength(1)

    lib.shared.get('sh1')!.rows.push(row({ id: 'o2' }))
    live.handlers.onAlbum!({ album: 'sh1', entity: 'asset', id: 'o2', op: 'upsert' })
    await wait()
    await flush()
    expect(store.list(sharedAlbum).photos).toHaveLength(2)
    expect(store.album('sh1')?.count).toBe(2)

    lib.shared.delete('sh1')
    live.handlers.onAlbum!({ album: 'sh1', entity: 'share', id: 's1', op: 'delete' })
    await wait()
    expect(store.sharedAlbums().albums).toEqual([])
    expect(store.album('sh1')).toBeUndefined()
  })

  it('bumps the share revision of an own album on a share event, and shared-reset refetches the list', async () => {
    const lib = fakeLibrary()
    const live = liveAlbums()
    const created = await lib.api.createAlbum('Mine', [])
    const store = makeStore(lib, live.connector)
    await flush()
    expect(store.shareRevision(created.id)).toBe(0)
    live.handlers.onAlbum!({ album: created.id, entity: 'share', id: 's9', op: 'upsert' })
    expect(store.shareRevision(created.id)).toBe(1)
    await wait()
    expect(lib.api.albums).toHaveBeenCalledTimes(2)

    lib.share('sh2', 'Later', 'viewer')
    live.handlers.onSharedReset!()
    await wait()
    expect(store.sharedAlbums().albums.map((a) => a.id)).toEqual(['sh2'])
  })

  it('leaves an album, and says so when leaving fails', async () => {
    const lib = fakeLibrary()
    lib.share('sh1', 'Goa', 'viewer')
    const store = makeStore(lib)
    const notices: StoreNotice[] = []
    store.onNotice((n) => notices.push(n))
    await flush()
    await store.leaveAlbum('sh1')
    expect(lib.api.leaveAlbum).toHaveBeenCalledWith('sh1')
    expect(store.sharedAlbums().albums).toEqual([])
    lib.api.leaveAlbum.mockRejectedValueOnce(new Error('offline'))
    await expect(store.leaveAlbum('sh1')).rejects.toThrow()
    expect(notices).toEqual(['leaveFailed'])
  })

  it('a contributor adds to and removes from a shared album; the count comes from the server', async () => {
    const lib = fakeLibrary([row({ id: 'mine1' })])
    lib.share('sh1', 'Goa', 'contributor', [row({ id: 'o1' })])
    lib.api.addToAlbum.mockImplementation(async (_id: string, ids: string[]) => {
      lib.shared.get('sh1')!.rows.push(...ids.map((id) => lib.rows.get(id)!))
      return ids.length
    })
    lib.api.removeFromAlbum.mockImplementation(async () => 0)
    const store = makeStore(lib)
    await flush()
    const added = await store.addToAlbum({ albumId: 'sh1' }, ['mine1'])
    expect(added.name).toBe('Goa')
    expect(store.album('sh1')?.count).toBe(2)
    await expect(store.removeFromAlbum('sh1', ['o1'])).resolves.toBe(0)
  })
})

describe('ServerLibraryStore: the timeline (OP-035)', () => {
  /** n rows with UUID ids (the index carries 16-byte ids), newest first. */
  const uuidRows = (n: number) =>
    Array.from({ length: n }, (_, i) => row({ id: uuidFrom(n - i), sortKey: `2024-01-01T00:00:00.${String(n - i).padStart(6, '0')}` }))

  function timelineStore(lib: ReturnType<typeof fakeLibrary>, all: AssetRow[], events: EventsConnector | null = null) {
    const fetchImpl = vi.fn(async () => new Response(encodeIndex(all.map((r) => entryFromRow(r)), 1), { status: 200, headers: { ETag: '"t"', 'Content-Type': MEDIA_TYPE } }))
    const store = new ServerLibraryStore(lib.api, { events, syncDelayMs: 0, pollMs: 1000, timelineFetch: fetchImpl as unknown as typeof fetch })
    store.start()
    stores.push(store)
    return store
  }

  it('gives one loader per list, rows on request in chunks of 500, each id asked for once', async () => {
    const all = uuidRows(1200)
    const lib = fakeLibrary(all)
    lib.api.firstRows.mockRejectedValue(new Error('offline')) // then every row is asked for by id
    const store = timelineStore(lib, all)
    const loader = store.timeline(timeline)!
    expect(store.timeline(timeline)).toBe(loader)
    expect(store.timeline({ view: 'trash', album: null, query: '' })).toBeNull()
    await loader.load()
    expect(loader.index!.count).toBe(1200)
    // Nothing fetched until asked; then in chunks of 500, and an id asked for twice at once goes out once.
    expect(store.photo(uuidFrom(1200))).toBeUndefined()
    const ids = all.map((r) => r.id)
    await Promise.all([store.loadPhotos(ids.slice(0, 1100)), store.loadPhotos(ids.slice(0, 10))])
    expect(lib.api.rows.mock.calls.map(([chunk]) => chunk.length)).toEqual([500, 500, 100])
    expect(store.photo(uuidFrom(1200))).toBeDefined()
    // Loaded and missing ids are not asked for again.
    await store.loadPhotos([ids[0], uuidFrom(99_999)])
    await store.loadPhotos([uuidFrom(99_999)])
    expect(lib.api.rows.mock.calls.map(([chunk]) => chunk)).toEqual([ids.slice(0, 500), ids.slice(500, 1000), ids.slice(1000, 1100), [uuidFrom(99_999)]])
  })

  it('asks for the first rows together with the index; the tiles wait for them and ask only for the rest', async () => {
    const all = uuidRows(400)
    const lib = fakeLibrary(all)
    let answer = () => {}
    lib.api.firstRows.mockImplementationOnce(async () => {
      await new Promise<void>((resolve) => (answer = resolve))
      return { items: all.slice(0, 150), syncToken: '0' }
    })
    const store = timelineStore(lib, all)
    const loader = store.timeline({ ...timeline, view: 'favorites', query: 'img' })!
    expect(lib.api.firstRows).not.toHaveBeenCalled() // not while a page renders
    await loader.load()
    expect(lib.api.firstRows.mock.calls).toEqual([[loader.filter]])
    const ids = all.map((r) => r.id)
    const screen = store.loadPhotos(ids.slice(0, 100))
    const more = store.loadPhotos(ids.slice(50, 160))
    await flush()
    // What cannot be among the first rows does not wait for them.
    expect(lib.api.rows.mock.calls).toEqual([[ids.slice(150, 160)]])
    expect(store.photoState(ids[0])).toBe('loading')
    expect(store.photoState(ids[155])).toBe('ready')
    answer()
    await Promise.all([screen, more])
    expect(store.photo(ids[0])).toBeDefined()
    expect(lib.api.rows.mock.calls).toEqual([[ids.slice(150, 160)]])
    // Only the first index of a list: one that is checked again has its rows.
    await loader.load()
    expect(lib.api.firstRows).toHaveBeenCalledTimes(1)
    // Rows are not listed in an album's own order.
    await store.timeline({ view: 'albums', album: 'al1', query: '', sort: 'album' })!.load()
    expect(lib.api.firstRows).toHaveBeenCalledTimes(1)
  })

  /** Past the timers that gather a burst of events. */
  const settle = () => new Promise((resolve) => setTimeout(resolve, 10))

  describe('with answers that were asked for before the library opened', () => {
    const indexOf = (all: AssetRow[]) =>
      ({ status: 200, buffer: encodeIndex(all.map((r) => entryFromRow(r)), 1), etag: '"early"', keyKind: 'taken' }) as const
    /** A store as the page makes it: the first list loads before the live stream opens. */
    const openWith = (lib: ReturnType<typeof fakeLibrary>, all: AssetRow[], early: EarlyAnswers | null) => {
      const fetchImpl = vi.fn(async () => new Response(encodeIndex(all.map((r) => entryFromRow(r)), 1), { status: 200, headers: { ETag: '"t"', 'Content-Type': MEDIA_TYPE } }))
      const take = vi.fn(() => early)
      const store = new ServerLibraryStore(lib.api, { events: null, syncDelayMs: 0, pollMs: 1000, timelineFetch: fetchImpl as unknown as typeof fetch, early: take })
      stores.push(store)
      return { store, take, fetchImpl }
    }

    it('takes them for its first list, and asks for nothing itself', async () => {
      const all = uuidRows(3)
      const lib = fakeLibrary(all)
      const rows = Promise.resolve({ items: [...all], nextCursor: null, syncToken: '0' })
      const { store, take, fetchImpl } = openWith(lib, all, { index: Promise.resolve(indexOf(all)), rows })
      const loader = store.timeline(timeline)!
      const loaded = loader.load()
      store.start()
      expect((await loaded).count).toBe(3)
      await flush()
      expect(loader.etag).toBe('"early"')
      expect(store.photo(all[0].id)).toBeDefined()
      expect(fetchImpl).not.toHaveBeenCalled()
      expect(lib.api.firstRows).not.toHaveBeenCalled()
      // Once: a list that opens after the live stream began asks for itself.
      await store.timeline(favorites)!.load()
      expect(take).toHaveBeenCalledTimes(1)
      expect(fetchImpl).toHaveBeenCalledTimes(1)
    })

    it('asks as usual when they failed', async () => {
      const all = uuidRows(3)
      const lib = fakeLibrary(all)
      const { store, fetchImpl } = openWith(lib, all, { index: Promise.reject(new Error('refused')), rows: Promise.reject(new Error('refused')) })
      expect((await store.timeline(timeline)!.load()).count).toBe(3)
      await flush()
      expect(fetchImpl).toHaveBeenCalledTimes(1)
      expect(lib.api.firstRows).toHaveBeenCalledTimes(1)
      expect(store.photo(all[0].id)).toBeDefined()
    })
  })

  it('reads again what changed between the first rows and what the store knows already', async () => {
    const all = uuidRows(3)
    const lib = fakeLibrary(all)
    const old = { items: [...all], syncToken: '0' }
    lib.upsert({ ...all[0], fileName: 'renamed.jpg', rev: 2 })
    lib.api.firstRows.mockResolvedValueOnce(old)
    const store = timelineStore(lib, all)
    await flush() // the counts came first, with token 1
    await store.timeline(timeline)!.load()
    await settle()
    expect(lib.api.changes).toHaveBeenCalledWith('0')
    expect(store.photo(all[0].id)!.server!.fileName).toBe('renamed.jpg')
  })

  it('goes back to an answer from before the first rows, also while a sync is on its way', async () => {
    const all = uuidRows(3)
    const lib = fakeLibrary(all)
    const summary = await lib.api.summary()
    lib.upsert({ ...all[0], favorite: true }) // the library is at 1
    let count = () => {}
    lib.api.summary.mockImplementationOnce(async () => {
      await new Promise<void>((resolve) => (count = resolve))
      return summary
    })
    const store = timelineStore(lib, all)
    await store.timeline(timeline)!.load()
    await flush()
    let feed = () => {}
    const changes = lib.api.changes.getMockImplementation()!
    lib.api.changes.mockImplementationOnce(async (since) => {
      await new Promise<void>((resolve) => (feed = resolve))
      return changes(since)
    })
    const syncing = store.sync()
    count()
    await flush()
    feed()
    await syncing
    await settle()
    expect(lib.api.changes).toHaveBeenCalledWith('1')
    expect(lib.api.changes).toHaveBeenCalledWith('0')
    expect(store.counts().favorites).toBe(1)
  })

  it('does not make another list wait for the first rows', async () => {
    const all = uuidRows(3)
    const lib = fakeLibrary(all)
    const store = timelineStore(lib, all)
    lib.api.firstRows.mockRejectedValueOnce(new Error('offline'))
    await store.timeline(timeline)!.load()
    await flush()
    lib.api.firstRows.mockReturnValueOnce(new Promise(() => {}))
    void store.timeline({ ...timeline, view: 'favorites' })!.load()
    await store.loadPhotos([all[0].id])
    expect(store.photo(all[0].id)).toBeDefined()
  })

  it('makes up for a failed sync when the live stream comes back', async () => {
    const all = uuidRows(3)
    const lib = fakeLibrary(all)
    const live = liveConnector()
    const store = timelineStore(lib, all, live.connector)
    await store.timeline(timeline)!.load()
    live.handlers.onOpen!()
    live.handlers.onHello!(0)
    await settle()
    const changes = lib.api.changes.getMockImplementation()!
    lib.api.changes.mockRejectedValue(new Error('offline')) // the store's and the timeline's
    lib.upsert({ ...all[0], fileName: 'renamed.jpg', rev: 2 })
    live.handlers.onChange!()
    await settle()
    lib.api.changes.mockImplementation(changes)
    live.handlers.onOpen!()
    await settle()
    expect(store.photo(all[0].id)!.server!.fileName).toBe('renamed.jpg')
  })

  it('asks for changes when the live stream begins only if it is ahead', async () => {
    const all = uuidRows(3)
    const start = async (lib: ReturnType<typeof fakeLibrary>, hello: number, first: 'stream' | 'index') => {
      const live = liveConnector()
      const store = timelineStore(lib, all, live.connector)
      const loader = store.timeline(timeline)!
      const speak = () => {
        live.handlers.onOpen!()
        live.handlers.onHello!(hello)
      }
      if (first === 'stream') speak()
      await loader.load()
      await settle()
      if (first === 'index') speak()
      await settle()
      return loader
    }
    for (const first of ['stream', 'index'] as const) {
      const lib = fakeLibrary(all)
      lib.upsert(all[0]) // the library is at 1, and so is the index
      await start(lib, 1, first)
      expect(lib.api.changes).not.toHaveBeenCalled()

      const ahead = fakeLibrary(all)
      ahead.upsert(all[0])
      ahead.upsert({ ...all[1], favorite: true })
      const loader = await start(ahead, 2, first)
      expect(ahead.api.changes).toHaveBeenCalledWith('1')
      expect(loader.index!.syncToken).toBe(2)
    }
  })

  it('takes trashed photos out of the index at once, loaded or not', async () => {
    const all = uuidRows(20)
    const lib = fakeLibrary(all)
    const store = timelineStore(lib, all)
    const loader = store.timeline(timeline)!
    await loader.load()
    await store.loadPhotos([uuidFrom(20)])
    store.removePhotos([uuidFrom(20), uuidFrom(3)])
    expect(loader.index!.count).toBe(18)
    expect(loader.index!.indexOf(uuidFrom(3))).toBe(-1)
    expect(store.photo(uuidFrom(20))).toBeUndefined()
    await flush()
    expect(lib.api.trash).toHaveBeenCalledWith([uuidFrom(20), uuidFrom(3)])
  })
})

describe('ServerLibraryStore: correcting dates (OP-042)', () => {
  const dated = (id: string, local: string) => row({ id, sortKey: `${local}.000000`, takenAt: { local, tzOffsetMin: 0, source: 'exif' } })

  it('one photo goes by PATCH with its revision, and moves in the list when the date changes', async () => {
    const lib = fakeLibrary([dated('a', '2024-01-03T10:00:00'), dated('b', '2024-01-02T10:00:00'), dated('c', '2024-01-01T10:00:00')])
    const store = makeStore(lib)
    store.open(timeline)
    await flush()
    expect(store.list(timeline).photos.map((p) => p.id)).toEqual(['a', 'b', 'c'])
    const outcome = await store.editDates(['c'], { mode: 'set', local: '2024-02-01T00:00:00', timeZone: null })
    expect(outcome).toEqual({ changed: 1, skipped: 0 })
    expect(lib.api.setDate).toHaveBeenCalledWith('c', { mode: 'set', local: '2024-02-01T00:00:00', timeZone: null }, 1)
    expect(store.list(timeline).photos.map((p) => p.id)).toEqual(['c', 'a', 'b'])
    const photo = store.photo('c')!
    expect(photo.server!.takenAt.source).toBe('user')
    expect(photo.server!.takenAtOriginal).toMatchObject({ local: '2024-01-01T10:00:00', source: 'exif' })
    expect(photo.server!.rev).toBe(2)
  })

  it('on a conflict takes the current row and rejects, so the dialog can say so', async () => {
    const lib = fakeLibrary([dated('a', '2024-01-03T10:00:00')])
    const store = makeStore(lib)
    store.open(timeline)
    await flush()
    lib.rows.set('a', { ...lib.rows.get('a')!, rev: 4, takenAt: { local: '2024-01-09T00:00:00', tzOffsetMin: 0, source: 'user' } })
    await expect(store.editDates(['a'], { mode: 'set', local: '2024-02-01T00:00:00', timeZone: null })).rejects.toMatchObject({ status: 412 })
    expect(store.photo('a')!.server!.rev).toBe(4)
    expect(store.photo('a')!.server!.takenAt.local).toBe('2024-01-09T00:00:00')
  })

  it('several photos, and any shift or zone edit, go by the bulk route and sync afterwards', async () => {
    const lib = fakeLibrary([dated('a', '2024-01-03T10:00:00'), dated('b', '2024-01-02T10:00:00')])
    const store = makeStore(lib)
    store.open(timeline)
    await flush()
    const outcome = await store.editDates(['a', 'b'], { mode: 'shift', days: 0, hours: 1, minutes: 0 })
    expect(outcome).toEqual({ changed: 2, skipped: 0 })
    expect(lib.api.editDates).toHaveBeenCalledWith(['a', 'b'], { mode: 'shift', days: 0, hours: 1, minutes: 0 })
    await flush(10)
    expect(store.photo('a')!.server!.takenAt.local).toBe('2024-01-03T11:00:00')
    const one = await store.editDates(['a'], { mode: 'shift', days: 1, hours: 0, minutes: 0 })
    expect(one.changed).toBe(1)
    expect(lib.api.setDate).not.toHaveBeenCalled()
    const none = await store.editDates(['gone'], { mode: 'shift', days: 1, hours: 0, minutes: 0 })
    expect(none).toEqual({ changed: 0, skipped: 1 })
  })
})

describe('ServerLibraryStore: setting locations', () => {
  const at = { mode: 'set', lat: 15.01, lon: 74.02 } as const

  it('one photo goes with If-Match; on a conflict the store takes the current row and rejects', async () => {
    const lib = fakeLibrary([row({ id: 'a' })])
    const store = makeStore(lib)
    store.open(timeline)
    await flush()
    expect(await store.editLocations(['a'], at)).toEqual({ changed: 1, skipped: 0 })
    expect(lib.api.setLocation).toHaveBeenCalledWith('a', at, 1)
    expect(store.photo('a')!.server!.location).toEqual({ lat: 15.01, lon: 74.02 })
    lib.rows.set('a', { ...lib.rows.get('a')!, rev: 9, location: null })
    await expect(store.editLocations(['a'], { mode: 'remove' })).rejects.toMatchObject({ status: 412 })
    expect(store.photo('a')!.server!).toMatchObject({ rev: 9, location: null })
  })

  it('any number goes a thousand at a time, and leaves the list of photos without a location at once', async () => {
    const ids = Array.from({ length: 1200 }, (_, i) => uuidFrom(i + 1))
    const lib = fakeLibrary(ids.slice(0, -1).map((id) => row({ id })))
    const store = makeStore(lib)
    const loader = store.timeline({ ...timeline, filter: { hasLocation: false } })!
    const other = store.timeline(timeline)!
    const removed = vi.spyOn(loader, 'removeIds')
    const kept = vi.spyOn(other, 'removeIds')
    expect(await store.editLocations(ids, at)).toEqual({ changed: 1199, skipped: 1 })
    expect(lib.api.editLocations.mock.calls.map(([chunk]) => chunk.length)).toEqual([1000, 200])
    expect(removed).toHaveBeenCalledWith(ids.slice(0, -1)) // not the one that was skipped
    expect(kept).not.toHaveBeenCalled()
    await store.editLocations(ids, { mode: 'reset' })
    expect(removed).toHaveBeenCalledTimes(1)
  })
})

describe('ServerLibraryStore: what is loading and what failed', () => {
  it('a photo asked for by id: loading, failed, then there; a photo that is gone is missing', async () => {
    const lib = fakeLibrary([row({ id: 'x1' })])
    lib.api.rows.mockRejectedValueOnce(new Error('offline'))
    const store = makeStore(lib)
    expect(store.photoState('x1')).toBe('unknown')
    void store.loadPhotos(['x1'])
    expect(store.photoState('x1')).toBe('loading')
    await flush()
    expect(store.photoState('x1')).toBe('failed')
    void store.loadPhotos(['x1', 'gone'])
    expect(store.photoState('x1')).toBe('loading')
    await flush()
    expect(store.photoState('x1')).toBe('ready')
    expect(store.photoState('gone')).toBe('missing')
  })

  it('a deep-linked photo that did not load can be asked for again', async () => {
    const lib = fakeLibrary([row({ id: 'x1' })])
    lib.api.asset.mockRejectedValueOnce(new Error('offline'))
    const store = makeStore(lib)
    store.requestPhoto('x1')
    await flush()
    expect(store.photoState('x1')).toBe('failed')
    store.requestPhoto('x1')
    await flush()
    expect(store.photoState('x1')).toBe('ready')
  })

  it('counts and albums: loading, failed, and loaded again on request', async () => {
    const lib = fakeLibrary([row({ id: 'x1' })])
    lib.api.albums.mockRejectedValue(new Error('offline'))
    const store = makeStore(lib)
    expect(store.metaState()).toBe('loading')
    await flush()
    expect(store.metaState()).toBe('failed')
    lib.api.albums.mockResolvedValue([])
    store.reloadMeta()
    expect(store.metaState()).toBe('loading')
    await flush()
    expect(store.metaState()).toBe('ready')
  })
})
