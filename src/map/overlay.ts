/**
 * Shapes the small maps draw over the tiles (OP-046): dots for photos and the circle of a personal place, in the
 * app's colours. Framework-free apart from the token lookup, unit-tested in overlay.test.ts.
 */
import type { BBox } from './geo'

type Point = { lat: number; lon: number }

const EARTH_M = 6_371_008.8
const rad = (degrees: number) => (degrees * Math.PI) / 180
const deg = (radians: number) => (radians * 180) / Math.PI

/**
 * A circle on the ground as a polygon ring of `[lon, lat]`, closed. Longitudes run on past 180° instead of wrapping,
 * as MapLibre wants them.
 */
export function circleRing(centre: Point, radiusM: number, steps = 64): Array<[number, number]> {
  const angle = radiusM / EARTH_M
  const lat = rad(centre.lat)
  const ring: Array<[number, number]> = []
  for (let i = 0; i <= steps; i++) {
    const bearing = (2 * Math.PI * (i % steps)) / steps
    const at = Math.asin(Math.sin(lat) * Math.cos(angle) + Math.cos(lat) * Math.sin(angle) * Math.cos(bearing))
    const dLon = Math.atan2(Math.sin(bearing) * Math.sin(angle) * Math.cos(lat), Math.cos(angle) - Math.sin(lat) * Math.sin(at))
    ring.push([centre.lon + deg(dLon), deg(at)])
  }
  return ring
}

/** The box around a circle, for fitting a map to a personal place. */
export function circleBounds(centre: Point, radiusM: number): BBox {
  const dLat = deg(radiusM / EARTH_M)
  const dLon = Math.min(180, dLat / Math.max(0.01, Math.cos(rad(centre.lat))))
  return {
    west: Math.max(-180, centre.lon - dLon),
    south: Math.max(-90, centre.lat - dLat),
    east: Math.min(180, centre.lon + dLon),
    north: Math.min(90, centre.lat + dLat),
  }
}

export const pointsData = (points: readonly Point[]) => ({
  type: 'FeatureCollection' as const,
  features: points.map((p) => ({ type: 'Feature' as const, properties: {}, geometry: { type: 'Point' as const, coordinates: [p.lon, p.lat] } })),
})

export const circleData = (centre: Point | null, radiusM: number | null) => ({
  type: 'FeatureCollection' as const,
  features:
    centre && radiusM
      ? [{ type: 'Feature' as const, properties: {}, geometry: { type: 'Polygon' as const, coordinates: [circleRing(centre, radiusM)] } }]
      : [],
})

/** The accent of the design tokens in sRGB: MapLibre's style colours do not take `oklch()`. */
export const MAP_ACCENT = '#00836b'
