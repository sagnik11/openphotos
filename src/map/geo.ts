/**
 * Bounding boxes on the map (OP-045), in the server's filter shape: `{west, south, east, north}` in degrees, where
 * `west` greater than `east` crosses the antimeridian (server/README.md, "Filters and facets"). MapLibre reports
 * bounds unwrapped (a view centred on 180° gives west 170, east 190), so everything that leaves the map goes through
 * `normalizeBounds` first. Framework-free, unit-tested in geo.test.ts.
 */

export type BBox = { west: number; south: number; east: number; north: number }
export type Position = { lat: number; lon: number; zoom: number }

export const WORLD: BBox = { west: -180, south: -90, east: 180, north: 90 }

const mod = (x: number, n: number) => ((x % n) + n) % n
const clampLat = (lat: number) => Math.max(-90, Math.min(90, lat))

/** A west edge in [-180, 180). */
export const wrapWest = (lon: number) => mod(lon + 180, 360) - 180
/** An east edge in (-180, 180]. */
export const wrapEast = (lon: number) => 180 - mod(180 - lon, 360)

/** The longitudes a box spans, 0 to 360. */
export function bboxWidth(b: BBox): number {
  if (b.west === -180 && b.east === 180) return 360
  return b.west > b.east ? b.east - b.west + 360 : b.east - b.west
}

export const crossesAntimeridian = (b: BBox) => b.west > b.east

/** Unwrapped bounds (as MapLibre gives them) to a box in the filter's shape; the whole world when wider than it. */
export function normalizeBounds(west: number, south: number, east: number, north: number): BBox {
  const s = clampLat(Math.min(south, north))
  const n = clampLat(Math.max(south, north))
  if (!(east - west < 360)) return { ...WORLD, south: s, north: n }
  const w = wrapWest(west)
  const e = wrapEast(east)
  // An empty span (west === east after wrapping) cannot come from a real view; treat it as the world.
  if (w === e) return { ...WORLD, south: s, north: n }
  return { west: w, south: s, east: e, north: n }
}

export function containsPoint(b: BBox, lat: number, lon: number): boolean {
  if (lat < b.south || lat > b.north) return false
  if (bboxWidth(b) >= 360) return true
  return crossesAntimeridian(b) ? lon >= b.west || lon <= b.east : lon >= b.west && lon <= b.east
}

/** Whether `inner` lies inside `outer` (longitudes on the circle, so either may cross the antimeridian). */
export function containsBBox(outer: BBox, inner: BBox): boolean {
  if (inner.south < outer.south || inner.north > outer.north) return false
  const wo = bboxWidth(outer)
  if (wo >= 360) return true
  const wi = bboxWidth(inner)
  if (wi > wo) return false
  return mod(inner.west - outer.west, 360) + wi <= wo + 1e-9
}

/** The box grown by `fraction` of its size on every side (a fetch covers a little more than the view). */
export function padBBox(b: BBox, fraction: number): BBox {
  const width = bboxWidth(b)
  const height = b.north - b.south
  const dx = width * fraction
  const dy = height * fraction
  const south = clampLat(b.south - dy)
  const north = clampLat(b.north + dy)
  if (width + 2 * dx >= 360) return { ...WORLD, south, north }
  return { west: wrapWest(b.west - dx), south, east: wrapEast(b.east + dx), north }
}

/**
 * The smallest box around the points. Longitudes wrap: points at 179° and -179° give a box 2° wide that crosses the
 * antimeridian, not one 358° wide. Null for no points.
 */
export function boundsOfPoints(points: Iterable<{ lat: number; lon: number }>): BBox | null {
  let south = Infinity
  let north = -Infinity
  const lons: number[] = []
  for (const p of points) {
    south = Math.min(south, p.lat)
    north = Math.max(north, p.lat)
    lons.push(wrapWest(p.lon))
  }
  if (lons.length === 0) return null
  lons.sort((a, b) => a - b)
  // The box is the circle minus its largest empty gap between neighbouring longitudes.
  let gap = lons[0]! + 360 - lons[lons.length - 1]!
  let west = lons[0]!
  let east = lons[lons.length - 1]!
  for (let i = 1; i < lons.length; i++) {
    const g = lons[i]! - lons[i - 1]!
    if (g > gap) {
      gap = g
      west = lons[i]!
      east = lons[i - 1]!
    }
  }
  return { west, south, east, north }
}

/** A box as MapLibre's `fitBounds` takes it: `[[west, south], [east, north]]`, east unwrapped past 180 when crossing. */
export function toLngLatBounds(b: BBox): [[number, number], [number, number]] {
  const east = crossesAntimeridian(b) ? b.east + 360 : b.east
  return [
    [b.west, b.south],
    [east, b.north],
  ]
}

const round = (value: number, places: number) => {
  const f = 10 ** places
  return Math.round(value * f) / f
}

/** Map position from the URL (`ll=lat,lon&z=zoom`, 07 section 2.1); null when absent or not valid. */
export function parsePosition(ll: string | null, z: string | null): Position | null {
  if (!ll) return null
  const parts = ll.split(',')
  if (parts.length !== 2 || parts.some((p) => p.trim() === '')) return null
  const lat = Number(parts[0])
  const lon = Number(parts[1])
  const zoom = z === null || z === '' ? 2 : Number(z)
  if (![lat, lon, zoom].every(Number.isFinite)) return null
  if (Math.abs(lat) > 90 || Math.abs(lon) > 180 || zoom < 0 || zoom > 22) return null
  return { lat, lon, zoom }
}

/** The URL form of a position: four decimals for the centre (about 11 m), two for the zoom. */
export function formatPosition(p: Position): { ll: string; z: string } {
  return { ll: `${round(clampLat(p.lat), 4)},${round(wrapEast(p.lon), 4)}`, z: String(round(p.zoom, 2)) }
}

/** The box for the server: six decimals (about 0.1 m) are plenty and keep request bodies short. */
export function roundBBox(b: BBox): BBox {
  return { west: round(b.west, 6), south: round(b.south, 6), east: round(b.east, 6), north: round(b.north, 6) }
}
