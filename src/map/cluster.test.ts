import { describe, expect, it } from 'vitest'
import { CLUSTER_MAX_ZOOM, PhotoClusters, type MapPoint } from './cluster'
import { WORLD } from './geo'

const at = (id: string, lat: number, lon: number, rank: number): MapPoint => ({ id, lat, lon, rank })
const paris = [at('p3', 48.8606, 2.3376, 3), at('p1', 48.8584, 2.2945, 1), at('p2', 48.853, 2.3499, 2)]
const sydney = at('s0', -33.8568, 151.2153, 0)

describe('PhotoClusters', () => {
  it('groups neighbours, counts them and remembers the newest', () => {
    const markers = new PhotoClusters([...paris, sydney]).markers(WORLD, 2)
    expect(markers).toHaveLength(2)
    expect(markers.find((m) => m.kind === 'photo')).toMatchObject({
      id: 's0',
      key: 'p:s0',
      lat: expect.closeTo(-33.8568, 3),
      lon: expect.closeTo(151.2153, 3),
    })
    expect(markers.find((m) => m.kind === 'cluster')).toMatchObject({ count: 3, topId: 'p1' })
  })

  it('splits at the expansion zoom', () => {
    const clusters = new PhotoClusters([...paris, sydney])
    const cluster = clusters.markers(WORLD, 2).find((m) => m.kind === 'cluster')
    if (cluster?.kind !== 'cluster') throw new Error('expected a cluster')
    const zoom = clusters.expansionZoom(cluster.clusterId)
    expect(zoom).toBeGreaterThan(2)
    expect(clusters.canExpand(cluster.clusterId)).toBe(true)
    expect(clusters.markers(WORLD, zoom).length).toBeGreaterThan(2)
    expect(clusters.markers(WORLD, CLUSTER_MAX_ZOOM).every((m) => m.kind === 'photo')).toBe(true)
  })

  it('knows a stack: photos at one spot never split', () => {
    const clusters = new PhotoClusters([at('a', 10, 10, 0), at('b', 10, 10, 1)])
    const [stack] = clusters.markers(WORLD, 5)
    if (stack?.kind !== 'cluster') throw new Error('expected a cluster')
    expect(stack).toMatchObject({ count: 2, topId: 'a' })
    expect(clusters.canExpand(stack.clusterId)).toBe(false)
  })

  it('still draws a stack as a stack when zoomed all the way in', () => {
    const clusters = new PhotoClusters([at('a', 10, 10, 0), at('b', 10, 10, 1)])
    expect(clusters.markers(WORLD, 22)).toMatchObject([{ kind: 'cluster', count: 2 }])
  })

  it('finds both sides of a view over the antimeridian', () => {
    const clusters = new PhotoClusters([at('east', -18, 178, 0), at('west', -14, -171, 1), at('far', 0, 0, 2)])
    const ids = clusters.markers({ west: 170, south: -30, east: -165, north: 0 }, 8).map((m) => (m.kind === 'photo' ? m.id : ''))
    expect(ids.sort()).toEqual(['east', 'west'])
  })

  it('caps the markers, biggest clusters first', () => {
    const lone = Array.from({ length: 30 }, (_, i) => at(`l${i}`, 0, -170 + i * 10, 10 + i))
    const markers = new PhotoClusters([...lone, ...paris]).markers(WORLD, 6, 5)
    expect(markers).toHaveLength(5)
    expect(markers[0]).toMatchObject({ kind: 'cluster', count: 3 })
  })

  it('has nothing to show for no photos', () => {
    expect(new PhotoClusters([]).markers(WORLD, 3)).toEqual([])
  })
})
