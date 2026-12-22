/**
 * Client-side clustering of the photos on the map (OP-045, 07 section 2.2) with `supercluster` (ISC): radius 60 px,
 * clusters at every zoom the map reaches, so photos at one spot stay one marker instead of hiding each other. Each cluster remembers its newest photo (the lowest `rank`), which a cluster marker shows
 * as its thumbnail once the map is zoomed in. Framework-free, unit-tested in cluster.test.ts.
 */
import Supercluster, { type ClusterProperties } from 'supercluster'
import type { BBox } from './geo'

/** A photo with a position; `rank` is its place in the list, 0 the newest. */
export type MapPoint = { id: string; lat: number; lon: number; rank: number }

export type MapMarker =
  | { kind: 'photo'; key: string; id: string; lat: number; lon: number }
  | { kind: 'cluster'; key: string; clusterId: number; count: number; topId: string; lat: number; lon: number }

type PointProps = { id: string; rank: number }
type ClusterProps = { top: number; topId: string }

export const CLUSTER_RADIUS = 60
/** The deepest zoom, of the clusters and of the map. */
export const CLUSTER_MAX_ZOOM = 19
/** At most this many markers are in the DOM at once; the biggest clusters win. */
export const MAX_MARKERS = 200

export class PhotoClusters {
  private readonly index: Supercluster<PointProps, ClusterProps>
  readonly size: number
  private readonly maxZoom: number

  constructor(points: readonly MapPoint[], options: { radius?: number; maxZoom?: number } = {}) {
    this.maxZoom = options.maxZoom ?? CLUSTER_MAX_ZOOM
    this.index = new Supercluster<PointProps, ClusterProps>({
      radius: options.radius ?? CLUSTER_RADIUS,
      maxZoom: this.maxZoom,
      map: (p) => ({ top: p.rank, topId: p.id }),
      reduce: (acc, p) => {
        if (p.top < acc.top) {
          acc.top = p.top
          acc.topId = p.topId
        }
      },
    })
    this.index.load(
      points.map((p) => ({
        type: 'Feature' as const,
        geometry: { type: 'Point' as const, coordinates: [p.lon, p.lat] },
        properties: { id: p.id, rank: p.rank },
      })),
    )
    this.size = points.length
  }

  /** The markers for a box at a zoom (supercluster splits a box that crosses the antimeridian itself). */
  markers(bbox: BBox, zoom: number, limit = MAX_MARKERS): MapMarker[] {
    if (this.size === 0) return []
    const z = Math.min(this.maxZoom, Math.max(0, Math.floor(zoom)))
    const features = this.index.getClusters([bbox.west, bbox.south, bbox.east, bbox.north], z)
    const out: MapMarker[] = features.map((f) => {
      const [lon, lat] = f.geometry.coordinates as [number, number]
      const props = f.properties as Partial<ClusterProperties & ClusterProps & PointProps>
      if (props.cluster) {
        const clusterId = props.cluster_id!
        return { kind: 'cluster', key: `c${z}:${clusterId}`, clusterId, count: props.point_count!, topId: props.topId!, lat, lon }
      }
      return { kind: 'photo', key: `p:${props.id!}`, id: props.id!, lat, lon }
    })
    if (out.length <= limit) return out
    const count = (m: MapMarker) => (m.kind === 'cluster' ? m.count : 1)
    return out.sort((a, b) => count(b) - count(a)).slice(0, limit)
  }

  /** The zoom at which a cluster splits; above `CLUSTER_MAX_ZOOM` it never does (photos at the same spot). */
  expansionZoom(clusterId: number): number {
    return this.index.getClusterExpansionZoom(clusterId)
  }

  /** Whether zooming in can split the cluster, or its photos share one spot (a stack). */
  canExpand(clusterId: number): boolean {
    return this.expansionZoom(clusterId) <= this.maxZoom
  }
}
