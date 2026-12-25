import { afterEach, describe, expect, it, vi } from 'vitest'
import { uuidFrom } from '../test/timeline'
import type { AssetRow, Changes } from '../store/api'
import { ApiError } from '../api/http'
import { encodeIndex, FLAG_FAVORITE, keyFromIso, MEDIA_TYPE, quantizeAspect, type IndexEntry } from './format'
import { fetchRows, TimelineIndexLoader, type LoaderEvent, type TimelineEventsConnector } from './indexLoader'
import { LayoutEngine, type PatchOp } from './layout'

const entry = (n: number, key: string, flags = 0): IndexEntry => ({
  id: uuidFrom(n),
  key: keyFromIso(key),
  aspect: quantizeAspect(3, 2),
  color: 0,
  flags,
  durationMs: 0,
})

const row = (n: number, sortKey: string, extra: Partial<AssetRow> = {}): AssetRow => ({
  id: uuidFrom(n),
  kind: 'photo',
  mime: 'image/jpeg',
  fileName: `IMG_${n}.JPG`,
  isRaw: false,
  pair: null,
  takenAt: { local: sortKey.slice(0, 19), tzOffsetMin: null, source: 'exif' },
  sortKey,
  uploadedAt: '2026-12-01T00:00:00Z',
  width: 6000,
  height: 4000,
  durationMs: null,
  thumbhash: null,
  color: null,
  favorite: false,
  rev: 1,
  previewStatus: 'ready',
  previewError: null,
  videoStatus: null,
  variants: {},
  ...extra,
})

const noChanges = (next: string): Changes => ({ assets: [], removedAssets: [], albums: [], removedAlbums: [], next, more: false })

/** A fake `POST /api/timeline/index` with ETags. */
function indexServer(initial: IndexEntry[], syncToken = 10) {
  const state = { entries: initial, syncToken, tag: 1, requests: [] as { body: unknown; ifNoneMatch: string | null }[] }
  const fetchImpl = vi.fn(async (_url: RequestInfo | URL, init?: RequestInit) => {
    const headers = new Headers(init?.headers)
    state.requests.push({ body: JSON.parse(String(init?.body)), ifNoneMatch: headers.get('If-None-Match') })
    expect(headers.get('X-OpenPhotos-CSRF')).toBe('1')
    expect(headers.get('Accept')).toBe(MEDIA_TYPE)
    const etag = `"tl1-${state.tag}"`
    if (headers.get('If-None-Match') === etag) return new Response(null, { status: 304, headers: { ETag: etag } })
    return new Response(encodeIndex(state.entries, state.syncToken), { status: 200, headers: { ETag: etag, 'Content-Type': MEDIA_TYPE } })
  })
  return { state, fetchImpl: fetchImpl as unknown as typeof fetch }
}

function ids(loader: TimelineIndexLoader): string[] {
  const index = loader.index!
  return Array.from({ length: index.count }, (_, i) => index.idAt(i))
}

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('TimelineIndexLoader', () => {
  it('loads with the filter, then revalidates with the ETag', async () => {
    const server = indexServer([entry(2, '2024-05-02T10:00:00'), entry(1, '2024-05-01T10:00:00')])
    const loader = new TimelineIndexLoader({ filter: { favorite: true, kind: 'photo', takenFrom: '2024-01-01' }, fetchImpl: server.fetchImpl, events: null })
    const events: LoaderEvent[] = []
    loader.subscribe((e) => events.push(e))
    const index = await loader.load()
    expect(index.count).toBe(2)
    expect(index.syncToken).toBe(10)
    expect(server.state.requests[0]).toEqual({ body: { favorite: true, kind: 'photo', takenFrom: '2024-01-01' }, ifNoneMatch: null })
    expect(events.map((e) => e.type)).toEqual(['reset'])
    // Unchanged: 304, same object, no event.
    expect(await loader.load()).toBe(index)
    expect(server.state.requests[1].ifNoneMatch).toBe('"tl1-1"')
    expect(events.length).toBe(1)
    // Changed on the server: a new index.
    server.state.tag = 2
    server.state.entries = [entry(3, '2024-05-03T10:00:00'), ...server.state.entries]
    const fresh = await loader.load()
    expect(fresh).not.toBe(index)
    expect(fresh.count).toBe(3)
    expect(events.length).toBe(2)
  })

  it('reports errors as ApiError', async () => {
    const fetchImpl = vi.fn(async () => new Response(JSON.stringify({ detail: { code: 'not_found', message: 'No such album.' } }), { status: 404 }))
    const loader = new TimelineIndexLoader({ filter: { albumId: uuidFrom(1) }, fetchImpl: fetchImpl as unknown as typeof fetch, events: null })
    await expect(loader.load()).rejects.toMatchObject({ status: 404, code: 'not_found' })
    const offline = new TimelineIndexLoader({ filter: {}, fetchImpl: (async () => Promise.reject(new TypeError('offline'))) as typeof fetch, events: null })
    await expect(offline.load()).rejects.toMatchObject({ status: 0 })
  })

  it('patches single changes from the feed and keeps the layout in step', async () => {
    const server = indexServer([
      entry(5, '2024-05-03T10:00:00'),
      entry(4, '2024-05-02T12:00:00'),
      entry(3, '2024-05-02T09:00:00'),
      entry(2, '2024-05-01T10:00:00'),
    ])
    let feed: Changes = noChanges('10')
    const asked: string[] = []
    const loader = new TimelineIndexLoader({
      filter: {},
      fetchImpl: server.fetchImpl,
      events: null,
      changes: async (since) => {
        asked.push(since)
        return feed
      },
    })
    const patches: PatchOp[][] = []
    loader.subscribe((e) => e.type === 'patch' && patches.push(e.ops))
    const index = await loader.load()
    const engine = new LayoutEngine()
    engine.load(index.layoutColumns().keys, index.layoutColumns().aspects)
    engine.setOptions({ width: 1000, targetRowHeight: 180, mode: 'day' })

    feed = {
      ...noChanges('14'),
      assets: [
        row(6, '2024-05-02T10:00:00.000000'), // new, between 4 and 3
        row(3, '2024-05-02T09:00:00.000000', { width: 1000, height: 3000, favorite: true }), // size and favorite
        row(4, '2024-04-30T08:00:00.000000'), // its date moved: it moves to the end
      ],
      removedAssets: [uuidFrom(5)],
    }
    await loader.sync()
    expect(asked).toEqual(['10'])
    expect(ids(loader)).toEqual([6, 3, 2, 4].map(uuidFrom))
    expect(index.syncToken).toBe(14)
    const at3 = index.indexOf(uuidFrom(3))
    expect(index.aspects[at3]).toBe(quantizeAspect(1, 3))
    expect(index.flags[at3] & FLAG_FAVORITE).toBeTruthy()
    expect(patches.length).toBe(1)
    const patched = engine.apply(patches[0])!
    const fresh = new LayoutEngine()
    fresh.load(index.layoutColumns().keys, index.layoutColumns().aspects)
    const full = fresh.setOptions({ width: 1000, targetRowHeight: 180, mode: 'day' })
    expect(Array.from(patched.tileWidth)).toEqual(Array.from(full.tileWidth))
    expect(Array.from(patched.groupKey)).toEqual(Array.from(full.groupKey))

    // Nothing new: no event.
    feed = noChanges('14')
    await loader.sync()
    expect(patches.length).toBe(1)
    expect(server.state.requests.length).toBe(1)
  })

  it('drops rows that stop matching the filter and adds ones that start', async () => {
    const server = indexServer([entry(2, '2024-05-02T10:00:00', FLAG_FAVORITE), entry(1, '2024-05-01T10:00:00', FLAG_FAVORITE)])
    let feed = noChanges('11')
    const loader = new TimelineIndexLoader({ filter: { favorite: true, takenTo: '2025-01-01' }, fetchImpl: server.fetchImpl, events: null, changes: async () => feed })
    await loader.load()
    feed = {
      ...noChanges('12'),
      assets: [
        row(2, '2024-05-02T10:00:00.000000', { favorite: false }),
        row(3, '2024-05-03T10:00:00.000000', { favorite: true }),
        row(4, '2025-02-01T10:00:00.000000', { favorite: true }), // outside the date range
      ],
    }
    await loader.sync()
    expect(ids(loader)).toEqual([3, 1].map(uuidFrom))
  })

  it('patches rows a filter can check, and refetches when it cannot (or the order is not the index order)', async () => {
    const start = [entry(2, '2024-05-02T10:00:00'), entry(1, '2023-05-01T10:00:00')]
    const changed: Changes = {
      ...noChanges('12'),
      assets: [
        row(3, '2024-06-03T10:00:00.000000', { kind: 'video', mime: 'video/mp4' }),
        row(4, '2024-06-03T09:00:00.000000'), // not a video
        row(5, '2022-06-03T10:00:00.000000', { kind: 'video', mime: 'video/mp4' }), // another year
        row(6, '2023-05-03T10:00:00.000000', { kind: 'video', mime: 'video/mp4' }), // in the month
      ],
    }
    const checkable = indexServer(start)
    const patched = new TimelineIndexLoader({
      filter: { kinds: ['video'], years: [2024], months: ['2023-05'] },
      fetchImpl: checkable.fetchImpl,
      events: null,
      changes: async () => changed,
    })
    await patched.load()
    await patched.sync()
    expect(ids(patched)).toEqual([3, 2, 6, 1].map(uuidFrom))
    expect(checkable.state.requests.length).toBe(1)

    for (const filter of [{ kinds: ['raw' as const] }, { cameraMakes: ['Canon'] }, { hasLocation: false }, { tagIds: [uuidFrom(9)] }, { q: 'beach' }, { sort: 'name-asc' as const }]) {
      const server = indexServer(start)
      const loader = new TimelineIndexLoader({ filter, fetchImpl: server.fetchImpl, events: null, changes: async () => changed })
      await loader.load()
      expect(server.state.requests[0].body).toEqual(filter)
      await loader.sync()
      expect(server.state.requests.length).toBe(2)
      expect(ids(loader)).toEqual([2, 1].map(uuidFrom))
    }
  })

  it('refetches after a bulk change, a reset, or a change to the album shown', async () => {
    const server = indexServer([entry(1, '2024-05-01T10:00:00')])
    let feed: Changes = noChanges('10')
    let failWith: ApiError | null = null
    const loader = new TimelineIndexLoader({
      filter: {},
      fetchImpl: server.fetchImpl,
      events: null,
      bulkThreshold: 3,
      changes: async () => {
        if (failWith) throw failWith
        return feed
      },
    })
    await loader.load()
    feed = { ...noChanges('20'), assets: [1, 2, 3, 4].map((n) => row(n + 10, '2024-06-01T10:00:00.000000')) }
    await loader.sync()
    expect(server.state.requests.length).toBe(2) // refetched (a 304 here: the fake did not change)

    failWith = new ApiError({ status: 410, code: 'sync_reset' })
    await loader.sync()
    expect(server.state.requests.length).toBe(3)

    const album = uuidFrom(77)
    const inAlbum = new TimelineIndexLoader({ filter: { albumId: album }, fetchImpl: server.fetchImpl, events: null, changes: async () => feed })
    await inAlbum.load()
    feed = { ...noChanges('21'), albums: [{ id: album, name: 'x', count: 2, cover: null, coverAssetId: null, createdAt: '', updatedAt: '' }] }
    await inAlbum.sync()
    expect(server.state.requests.length).toBe(5)
    // A row change without an album change: updates what is shown, never adds (membership is not in the row).
    feed = { ...noChanges('22'), assets: [row(99, '2024-06-01T10:00:00.000000'), row(1, '2024-05-01T10:00:00.000000', { width: 10, height: 10 })] }
    await inAlbum.sync()
    expect(ids(inAlbum)).toEqual([uuidFrom(1)])
    expect(inAlbum.index!.aspects[0]).toBe(quantizeAspect(1, 1))
    expect(server.state.requests.length).toBe(5)
  })

  it('follows the live stream: a change syncs, an album event or a reset refetches', async () => {
    vi.useFakeTimers()
    const server = indexServer([entry(1, '2024-05-01T10:00:00')])
    let handlers: Parameters<TimelineEventsConnector>[0] | null = null
    const close = vi.fn()
    const changes = vi.fn(async (since: string) => noChanges(since))
    const album = uuidFrom(5)
    const loader = new TimelineIndexLoader({
      filter: { albumId: album },
      fetchImpl: server.fetchImpl,
      changes,
      syncDelayMs: 50,
      events: (h) => {
        handlers = h
        return close
      },
    })
    await loader.load()
    loader.start()
    handlers!.onChange()
    handlers!.onChange()
    await vi.advanceTimersByTimeAsync(60)
    expect(changes).toHaveBeenCalledTimes(1) // coalesced
    handlers!.onAlbum(uuidFrom(6)) // another album: ignored
    await vi.advanceTimersByTimeAsync(60)
    expect(server.state.requests.length).toBe(1)
    handlers!.onAlbum(album)
    handlers!.onChange() // the refetch wins
    await vi.advanceTimersByTimeAsync(60)
    expect(server.state.requests.length).toBe(2)
    handlers!.onReset()
    await vi.advanceTimersByTimeAsync(60)
    expect(server.state.requests.length).toBe(3)
    loader.dispose()
    expect(close).toHaveBeenCalled()
  })
})

describe('fetchRows', () => {
  it('asks 500 ids at a time', async () => {
    const sizes: number[] = []
    vi.spyOn(globalThis, 'fetch').mockImplementation((async (_url: RequestInfo | URL, init?: RequestInit) => {
      const body = JSON.parse(String(init?.body)) as { ids: string[] }
      sizes.push(body.ids.length)
      return new Response(JSON.stringify({ items: [], missing: body.ids.slice(0, 1), syncToken: '1' }), { status: 200 })
    }) as typeof fetch)
    const all = Array.from({ length: 1200 }, (_, i) => uuidFrom(i + 1))
    const { missing } = await fetchRows(all)
    expect(sizes).toEqual([500, 500, 200])
    expect(missing).toEqual([all[0], all[500], all[1000]])
  })
})
