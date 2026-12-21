import { afterEach, describe, expect, it, vi } from 'vitest'
import { fakeLibrary, flush, row } from '../test/library'
import { placeholderFor, rowToPhoto } from './rows'
import { ServerLibraryStore, type EventsConnector } from './server'
import type { LibraryQuery, StoreNotice } from './types'

const timeline: LibraryQuery = { view: 'photos', album: null, query: '' }
const favorites: LibraryQuery = { view: 'favorites', album: null, query: '' }

/** n rows, newest first by sort key. */
const rows = (n: number) =>
  Array.from({ length: n }, (_, i) => row({ id: `a${String(i).padStart(4, '0')}`, sortKey: `2024-01-01T00:00:00.${String(i).padStart(6, '0')}` }))

function liveConnector() {
  const handlers: { onChange?: () => void; onOpen?: () => void; onFail?: () => void } = {}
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
