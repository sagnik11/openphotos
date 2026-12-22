/**
 * The photos on the map (OP-045): fetched through the shared filter model (`POST /api/assets/query` with
 * `hasLocation` and `bbox`, server/README.md "Filters and facets") and kept in a bounded cache.
 *
 *  - A fetch takes at most `MAX_PAGES` pages of `PAGE_LIMIT` rows, newest first, so one area costs a bounded number of
 *    requests whatever the library holds. When the area has more, the newest are shown and the exact count in view
 *    comes from `POST /api/facets` (`total`).
 *  - An area whose fetch came back complete is remembered: the map never asks again for a view inside it (zooming in,
 *    panning within it). A small library is one request in all.
 *  - The cache holds at most `MAX_CACHED` photos; past that it keeps only the latest area.
 *
 * Rows place a photo by `location` (`{lat, lon}`), which the server sends for the user's own files only.
 */
import { postJson } from '../api/http'
import type { AssetRow } from '../store/api'
import { compareRows, rowToPhoto } from '../store/rows'
import type { Photo } from '../types'
import { bboxWidth, containsBBox, containsPoint, roundBBox, type BBox } from './geo'

/** What the map shows: the whole library, one album, or a file-name search (`q`). */
export type MapScope = { albumId: string | null; q: string }

export type Located = { id: string; lat: number; lon: number; photo: Photo }

export const PAGE_LIMIT = 500
export const MAX_PAGES = 2
export const MAX_CACHED = 10_000

type Post = <T>(path: string, body: unknown, options: { signal?: AbortSignal }) => Promise<T>

function scopeBody(scope: MapScope): Record<string, unknown> {
  const body: Record<string, unknown> = {}
  if (scope.albumId) body.albumIds = [scope.albumId]
  if (scope.q) body.q = scope.q
  // TODO(OP-037 filter bar): add the active filter (years, kinds, cameras, ...) once its URL state exists.
  return body
}

/** The bbox part of a body: none for the whole world (the server filters nothing then). */
function bboxBody(bbox: BBox | null): Record<string, unknown> {
  return bbox && bboxWidth(bbox) < 360 ? { bbox: roundBBox(bbox) } : {}
}

export function toLocated(row: AssetRow): Located | null {
  const loc = row.location
  if (!loc || !Number.isFinite(loc.lat) || !Number.isFinite(loc.lon)) return null
  return { id: row.id, lat: loc.lat, lon: loc.lon, photo: rowToPhoto(row) }
}

export type PointsResult = { points: Located[]; complete: boolean }

/** The newest geotagged photos in a box (null: anywhere), at most `maxPages` pages. */
export async function fetchPoints(
  scope: MapScope,
  bbox: BBox | null,
  { signal, post = postJson, pageLimit = PAGE_LIMIT, maxPages = MAX_PAGES }: { signal?: AbortSignal; post?: Post; pageLimit?: number; maxPages?: number } = {},
): Promise<PointsResult> {
  const points: Located[] = []
  let cursor: string | null = null
  for (let page = 0; page < maxPages; page++) {
    const body: Record<string, unknown> = { ...scopeBody(scope), hasLocation: true, ...bboxBody(bbox), sort: 'taken-desc', limit: pageLimit, cursor }
    const data: { items: AssetRow[]; nextCursor: string | null } = await post('/api/assets/query', body, { signal })
    for (const row of data.items) {
      const p = toLocated(row)
      if (p) points.push(p)
    }
    cursor = data.nextCursor
    if (!cursor) return { points, complete: true }
  }
  return { points, complete: false }
}

export type LocationCounts = { withLocation: number; withoutLocation: number }

/** How many photos of the scope have a location and how many have none (the location facet). */
export async function fetchLocationCounts(scope: MapScope, { signal, post = postJson }: { signal?: AbortSignal; post?: Post } = {}): Promise<LocationCounts> {
  const data = await post<{ facets: { location: LocationCounts } }>('/api/facets', scopeBody(scope), { signal })
  return { withLocation: data.facets.location.withLocation, withoutLocation: data.facets.location.withoutLocation }
}

/** The exact number of geotagged photos in a box (for a view with more than one fetch brings). */
export async function fetchCountIn(scope: MapScope, bbox: BBox, { signal, post = postJson }: { signal?: AbortSignal; post?: Post } = {}): Promise<number> {
  const data = await post<{ total: number }>('/api/facets', { ...scopeBody(scope), hasLocation: true, ...bboxBody(bbox) }, { signal })
  return data.total
}

/** The photos without a location, one page at a time (the "No location" list). */
export async function fetchUnlocated(
  scope: MapScope,
  cursor: string | null,
  { signal, post = postJson, limit = 100 }: { signal?: AbortSignal; post?: Post; limit?: number } = {},
): Promise<{ photos: Photo[]; nextCursor: string | null }> {
  const body = { ...scopeBody(scope), hasLocation: false, sort: 'taken-desc', limit, cursor }
  const data = await post<{ items: AssetRow[]; nextCursor: string | null }>('/api/assets/query', body, { signal })
  return { photos: data.items.map(rowToPhoto), nextCursor: data.nextCursor }
}

const newestFirst = (a: Located, b: Located) => compareRows(a.photo, b.photo)

/** The photos fetched so far, and the areas known to be complete. */
export class PointCache {
  private byId = new Map<string, Located>()
  private regions: BBox[] = []
  private sorted: Located[] | null = null
  private readonly max: number

  constructor(max = MAX_CACHED) {
    this.max = max
  }

  get size() {
    return this.byId.size
  }

  /** Every photo in the box is cached already. */
  covers(bbox: BBox): boolean {
    return this.regions.some((r) => containsBBox(r, bbox))
  }

  add(points: readonly Located[], region: BBox, complete: boolean) {
    if (this.byId.size + points.length > this.max) {
      this.byId.clear()
      this.regions = []
    }
    for (const p of points) this.byId.set(p.id, p)
    if (complete) this.regions = [...this.regions.filter((r) => !containsBBox(region, r)), region]
    this.sorted = null
  }

  get(id: string): Located | undefined {
    return this.byId.get(id)
  }

  /** Every cached photo, newest first. */
  all(): Located[] {
    this.sorted ??= [...this.byId.values()].sort(newestFirst)
    return this.sorted
  }

  /** The cached photos in a box, newest first. */
  inView(bbox: BBox): Located[] {
    return this.all().filter((p) => containsPoint(bbox, p.lat, p.lon))
  }

  clear() {
    this.byId.clear()
    this.regions = []
    this.sorted = null
  }
}
