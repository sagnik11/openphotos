import { describe, expect, it } from 'vitest'
import { circleBounds, circleData, circleRing, pointsData } from './overlay'

const EARTH = 6_371_008.8
const rad = Math.PI / 180
function metres([lonA, latA]: [number, number], [lonB, latB]: [number, number]) {
  const h = Math.sin(((latB - latA) * rad) / 2) ** 2 + Math.cos(latA * rad) * Math.cos(latB * rad) * Math.sin(((lonB - lonA) * rad) / 2) ** 2
  return 2 * EARTH * Math.asin(Math.sqrt(h))
}

describe('circles on the ground', () => {
  it.each([
    [{ lat: 0, lon: 0 }, 200],
    [{ lat: 69.65, lon: 18.96 }, 50_000],
    [{ lat: -17.7, lon: 179.99 }, 5_000],
  ])('is as wide as its radius all round: %o, %d m', (centre, radius) => {
    const ring = circleRing(centre, radius)
    expect(ring).toHaveLength(65)
    expect(ring[0]).toEqual(ring.at(-1))
    for (const point of ring) expect(metres([centre.lon, centre.lat], point)).toBeCloseTo(radius, 2)
  })

  it('does not wrap across the antimeridian', () => {
    expect(Math.max(...circleRing({ lat: 0, lon: 179.99 }, 5_000).map(([lon]) => lon))).toBeGreaterThan(180)
  })

  it('has a box around it that holds it', () => {
    const { west, south, east, north } = circleBounds({ lat: 48.85, lon: 2.35 }, 1_000)
    for (const [lon, lat] of circleRing({ lat: 48.85, lon: 2.35 }, 1_000)) {
      expect(lon).toBeGreaterThan(west - 1e-6)
      expect(lon).toBeLessThan(east + 1e-6)
      expect(lat).toBeGreaterThan(south - 1e-6)
      expect(lat).toBeLessThan(north + 1e-6)
    }
    expect(circleBounds({ lat: 90, lon: 0 }, 1_000).north).toBe(90)
  })
})

it('draws points and at most one circle', () => {
  expect(pointsData([{ lat: 1, lon: 2 }]).features[0]!.geometry.coordinates).toEqual([2, 1])
  expect(circleData(null, 200).features).toEqual([])
  expect(circleData({ lat: 1, lon: 2 }, null).features).toEqual([])
  expect(circleData({ lat: 1, lon: 2 }, 200).features).toHaveLength(1)
})
