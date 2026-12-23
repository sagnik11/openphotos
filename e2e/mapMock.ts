import { closeSync, existsSync, openSync, readFileSync, readSync, statSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import type { Page, Route } from '@playwright/test'
import { FIRST_ROWS } from '../src/store/api'
import { facetsOf, matchesFilter, type FilterBody, type Mock, type Row } from './libraryMock'

// The map's side of the mocked server (OP-044, OP-045): the filter model's location fields on the listing and the
// facets, and `/api/maps`: a small style over the world archive the server really ships, read with Range requests.
// Register after `mockLibrary` (the route added last answers first); everything else falls through to it.

const MAPS = fileURLToPath(new URL('../server/assets/maps/', import.meta.url))
const ARCHIVE = `${MAPS}world.pmtiles`

type BBox = { west: number; south: number; east: number; north: number }
type Filter = FilterBody & { bbox?: BBox; albumIds?: string[]; limit?: number; cursor?: string | null }
type Place = { lat: number; lon: number }

export type MapMock = {
  /** Bodies of the listing's queries, in order. */
  queries: Filter[]
  /** The Range header and the status of each archive request. */
  ranges: Array<{ range: string | null; status: number }>
  /** Answers the style with a 500. */
  brokenStyle: boolean
}

/** The scope and the box; the filter bar's fields are `matchesFilter`'s. */
function inScope(m: Mock, r: Row, f: Filter): boolean {
  const at = r.location as Place | null | undefined
  if (f.bbox) {
    const { west, south, east, north } = f.bbox
    if (!at || at.lat < south || at.lat > north) return false
    if (west <= east ? at.lon < west || at.lon > east : at.lon < west && at.lon > east) return false
  }
  return !f.albumIds || f.albumIds.some((id) => m.albums.find((a) => a.id === id)?.members.has(r.id) || m.sharedAlbumRows(id)?.includes(r))
}

/** A light cut of the server's style (`maps/style.py`): land, water and country names, with its attribution. */
const style = (origin: string) => ({
  version: 8,
  name: 'OpenPhotos',
  glyphs: `${origin}/api/maps/fonts/{fontstack}/{range}.pbf`,
  sources: {
    world: {
      type: 'vector',
      url: `pmtiles://${origin}/api/maps/world-test.pmtiles`,
      attribution: '<a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">© OpenStreetMap contributors</a>',
    },
  },
  layers: [
    { id: 'background', type: 'background', paint: { 'background-color': '#f2efe9' } },
    { id: 'water', type: 'fill', source: 'world', 'source-layer': 'water', paint: { 'fill-color': '#c9dbe8' } },
    {
      id: 'places',
      type: 'symbol',
      source: 'world',
      'source-layer': 'places',
      layout: { 'text-field': ['get', 'name:en'], 'text-font': ['Noto Sans Regular'], 'text-size': 12 },
      paint: { 'text-color': '#4b4a50' },
    },
  ],
})

function archive(route: Route, mock: MapMock) {
  const range = route.request().headers().range ?? null
  const size = statSync(ARCHIVE).size
  const asked = /^bytes=(\d+)-(\d+)$/.exec(range ?? '')
  mock.ranges.push({ range, status: asked ? 206 : 200 })
  if (!asked) return route.fulfill({ status: 200, body: readFileSync(ARCHIVE) })
  const start = Number(asked[1])
  const end = Math.min(Number(asked[2]), size - 1)
  const body = Buffer.alloc(end - start + 1)
  const file = openSync(ARCHIVE, 'r')
  readSync(file, body, 0, body.length, start)
  closeSync(file)
  return route.fulfill({
    status: 206,
    headers: {
      'content-type': 'application/vnd.pmtiles',
      'content-range': `bytes ${start}-${end}/${size}`,
      'accept-ranges': 'bytes',
      etag: '"world-test"',
      'cache-control': 'private, max-age=31536000, immutable',
    },
    body,
  })
}

/** The user's photos, and for an album someone shared with them that album's. */
const rowsFor = (m: Mock, f: Filter) => (f.albumIds?.some((id) => m.sharedAlbumRows(id)) ? f.albumIds.flatMap((id) => m.sharedAlbumRows(id) ?? []) : m.rows)

export async function mockMap(page: Page, m: Mock): Promise<MapMock> {
  const mock: MapMock = { queries: [], ranges: [], brokenStyle: false }
  const json = (route: Route, body: unknown) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) }).catch(() => {})
  await page.route('**/api/assets/query', (route) => {
    const f = route.request().postDataJSON() as Filter
    // The timeline asks for its first rows here too; those are not the map's.
    if (f.limit !== FIRST_ROWS) mock.queries.push(f)
    const all = rowsFor(m, f).filter((r) => inScope(m, r, f) && matchesFilter(r, f)).sort((a, b) => (a.sortKey < b.sortKey ? 1 : -1))
    const start = f.cursor ? all.findIndex((r) => r.id === f.cursor) + 1 : 0
    const items = all.slice(start, start + (f.limit ?? 100))
    return json(route, { items, nextCursor: start + items.length < all.length ? items.at(-1)!.id : null, syncToken: '1' })
  })
  await page.route('**/api/facets', (route) => {
    const f = route.request().postDataJSON() as Filter
    // The map asks with `albumIds`; the filter bar's own `albumId` scope is the library mock's.
    if (f.albumId) return route.fallback()
    return json(route, facetsOf(rowsFor(m, f).filter((r) => inScope(m, r, f)), f, 1))
  })
  await page.route('**/api/maps/**', (route) => {
    const url = new URL(route.request().url())
    if (url.pathname.endsWith('/style.json')) return mock.brokenStyle ? route.fulfill({ status: 500, body: '' }) : json(route, style(url.origin))
    if (url.pathname.endsWith('.pmtiles')) return archive(route, mock)
    const font = /\/fonts\/([^/]+)\/(\d+-\d+\.pbf)$/.exec(decodeURIComponent(url.pathname))
    const file = font ? `${MAPS}fonts/${font[1]}/${font[2]}` : ''
    // A range that is not shipped is an empty glyph set, as on the server.
    return route.fulfill({ status: 200, contentType: 'application/x-protobuf', body: file && existsSync(file) ? readFileSync(file) : Buffer.alloc(0) })
  })
  return mock
}
