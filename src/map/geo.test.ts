import { describe, expect, it } from 'vitest'
import {
  bboxWidth,
  boundsOfPoints,
  containsBBox,
  containsPoint,
  crossesAntimeridian,
  formatPosition,
  normalizeBounds,
  padBBox,
  parsePosition,
  toLngLatBounds,
  WORLD,
} from './geo'

const box = (west: number, south: number, east: number, north: number) => ({ west, south, east, north })

describe('normalizeBounds', () => {
  it('keeps an ordinary view', () => {
    expect(normalizeBounds(2, 40, 10, 50)).toEqual(box(2, 40, 10, 50))
  })
  it('turns an unwrapped view over the antimeridian into west greater than east', () => {
    expect(normalizeBounds(170, -20, 190, 0)).toEqual(box(170, -20, -170, 0))
    expect(normalizeBounds(-190, -20, -170, 0)).toEqual(box(170, -20, -170, 0))
  })
  it('unwraps other world copies and keeps edges at 180 on their own side', () => {
    expect(normalizeBounds(362, 0, 370, 5)).toEqual(box(2, 0, 10, 5))
    expect(normalizeBounds(170, 0, 180, 5)).toEqual(box(170, 0, 180, 5))
    expect(normalizeBounds(180, 0, 190, 5)).toEqual(box(-180, 0, -170, 5))
  })
  it('is the whole world when the view is as wide, and clamps latitudes', () => {
    expect(normalizeBounds(-250, -95, 250, 95)).toEqual(WORLD)
    expect(normalizeBounds(-180, -85, 180, 85)).toEqual(box(-180, -85, 180, 85))
  })
})

describe('boxes on the circle', () => {
  const fiji = box(170, -25, -170, -10)
  it('measures and tests points across the antimeridian', () => {
    expect(crossesAntimeridian(fiji)).toBe(true)
    expect(bboxWidth(fiji)).toBe(20)
    expect(bboxWidth(WORLD)).toBe(360)
    expect(containsPoint(fiji, -18, 178)).toBe(true)
    expect(containsPoint(fiji, -18, -178)).toBe(true)
    expect(containsPoint(fiji, -18, 0)).toBe(false)
    expect(containsPoint(fiji, 0, 178)).toBe(false)
  })
  it('contains a box only when all of it is inside', () => {
    expect(containsBBox(fiji, box(175, -20, -175, -15))).toBe(true)
    expect(containsBBox(fiji, box(-179, -20, -171, -15))).toBe(true)
    expect(containsBBox(fiji, box(-175, -20, -160, -15))).toBe(false)
    expect(containsBBox(fiji, box(-170, -20, 170, -15))).toBe(false)
    expect(containsBBox(WORLD, fiji)).toBe(true)
    expect(containsBBox(fiji, WORLD)).toBe(false)
  })
  it('pads over the antimeridian and up to the world', () => {
    expect(padBBox(box(160, 0, 178, 10), 0.5)).toEqual(box(151, -5, -173, 15))
    expect(padBBox(box(-150, -80, 150, 80), 0.25)).toEqual(WORLD)
  })
})

describe('boundsOfPoints', () => {
  it('is null for none and tight for some', () => {
    expect(boundsOfPoints([])).toBeNull()
    expect(boundsOfPoints([{ lat: 48, lon: 2 }, { lat: 40, lon: -3 }])).toEqual(box(-3, 40, 2, 48))
    expect(boundsOfPoints([{ lat: 48, lon: 2 }])).toEqual(box(2, 48, 2, 48))
  })
  it('goes the short way round', () => {
    const b = boundsOfPoints([{ lat: -18, lon: 178 }, { lat: -14, lon: -171 }, { lat: -36, lon: 174 }])!
    expect(b).toEqual(box(174, -36, -171, -14))
    expect(toLngLatBounds(b)).toEqual([[174, -36], [189, -14]])
  })
})

describe('the position in the URL', () => {
  it('round-trips, rounded', () => {
    expect(formatPosition({ lat: 48.856613, lon: 2.352222, zoom: 5.256 })).toEqual({ ll: '48.8566,2.3522', z: '5.26' })
    expect(formatPosition({ lat: 0, lon: 190, zoom: 3 }).ll).toBe('0,-170')
    expect(parsePosition('48.8566,2.3522', '5.26')).toEqual({ lat: 48.8566, lon: 2.3522, zoom: 5.26 })
  })
  it('ignores what is not a position', () => {
    for (const [ll, z] of [[null, '3'], ['', '3'], ['1', '3'], [',', '3'], ['a,b', '3'], ['91,0', '3'], ['0,181', '3'], ['0,0', '99'], ['0,0', 'x']] as const) {
      expect(parsePosition(ll, z)).toBeNull()
    }
  })
})
