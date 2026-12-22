import { describe, expect, it } from 'vitest'
import type { AssetRow } from '../store/api'
import { WORLD } from './geo'
import { fetchCountIn, fetchLocationCounts, fetchPoints, fetchUnlocated, PointCache, toLocated } from './points'

const row = (n: number, location: AssetRow['location']): AssetRow => ({
  id: `id${n}`,
  kind: 'photo',
  mime: 'image/jpeg',
  fileName: `IMG_${n}.jpg`,
  isRaw: false,
  pair: null,
  takenAt: { local: '2024-01-01T10:00:00', tzOffsetMin: null, source: 'exif' },
  sortKey: `2024-01-01T10:00:00.${String(n).padStart(6, '0')}`,
  uploadedAt: '2024-01-02T00:00:00Z',
  width: 4,
  height: 3,
  durationMs: null,
  thumbhash: null,
  color: null,
  favorite: false,
  rev: 1,
  previewStatus: 'ready',
  previewError: null,
  videoStatus: null,
  variants: {},
  location,
})
const located = (n: number, lat: number, lon: number) => toLocated(row(n, { lat, lon }))!
const ids = (points: { id: string }[]) => points.map((p) => p.id)

/** A `post` that answers in turn and records the bodies. */
function answers(...replies: unknown[]) {
  const sent: Array<{ path: string; body: Record<string, unknown> }> = []
  const post = async <T>(path: string, body: unknown) => {
    sent.push({ path, body: body as Record<string, unknown> })
    return replies.shift() as T
  }
  return { post, sent }
}
const all = { albumId: null, q: '' }

describe('fetchPoints', () => {
  it('asks for the box, pages up to the bound and says when there is more', async () => {
    const { post, sent } = answers(
      { items: [row(3, { lat: 1, lon: 2 }), row(2, null)], nextCursor: 'c1' },
      { items: [row(1, { lat: 3, lon: 4 })], nextCursor: 'c2' },
    )
    const box = { west: 170, south: -20, east: -170, north: 0 }
    const result = await fetchPoints({ albumId: 'al', q: 'img' }, box, { post, pageLimit: 2, maxPages: 2 })
    expect(ids(result.points)).toEqual(['id3', 'id1'])
    expect(result.complete).toBe(false)
    expect(sent).toHaveLength(2)
    expect(sent[0]).toEqual({
      path: '/api/assets/query',
      body: { albumIds: ['al'], q: 'img', hasLocation: true, bbox: box, sort: 'taken-desc', limit: 2, cursor: null },
    })
    expect(sent[1]!.body.cursor).toBe('c1')
  })

  it('sends no box for the whole world', async () => {
    const { post, sent } = answers({ items: [], nextCursor: null })
    expect(await fetchPoints(all, WORLD, { post })).toEqual({ points: [], complete: true })
    expect(sent[0]!.body).not.toHaveProperty('bbox')
  })
})

it('counts through the facets and lists what has no location', async () => {
  const { post, sent } = answers(
    { total: 9, facets: { location: { withLocation: 2, withoutLocation: 7 } } },
    { total: 5 },
    { items: [row(1, null)], nextCursor: null },
  )
  expect(await fetchLocationCounts(all, { post })).toEqual({ withLocation: 2, withoutLocation: 7 })
  expect(await fetchCountIn(all, { west: 0, south: 0, east: 5, north: 5 }, { post })).toBe(5)
  expect(ids((await fetchUnlocated(all, null, { post })).photos)).toEqual(['id1'])
  expect(sent.map((s) => s.body.hasLocation)).toEqual([undefined, true, false])
})

describe('PointCache', () => {
  const europe = { west: -10, south: 35, east: 30, north: 60 }

  it('covers only areas that came back complete, and keeps newest first', () => {
    const cache = new PointCache()
    cache.add([located(1, 48, 2), located(5, 40, -3)], europe, true)
    expect(cache.covers({ west: 0, south: 45, east: 5, north: 50 })).toBe(true)
    expect(cache.covers(WORLD)).toBe(false)
    cache.add([located(3, -33, 151)], WORLD, false)
    expect(cache.covers(WORLD)).toBe(false)
    expect(ids(cache.all())).toEqual(['id5', 'id3', 'id1'])
  })

  it('lets go of the old areas when full', () => {
    const cache = new PointCache(2)
    cache.add([located(1, 48, 2), located(2, 40, -3)], europe, true)
    cache.add([located(3, -33, 151)], { west: 150, south: -40, east: 155, north: -30 }, true)
    expect(ids(cache.all())).toEqual(['id3'])
    expect(cache.covers(europe)).toBe(false)
  })
})
