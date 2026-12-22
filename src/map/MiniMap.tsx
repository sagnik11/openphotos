/**
 * The small map of a place page (OP-046, 07 section 3.3): still, showing the place's photos as dots (and a personal
 * place's circle). It takes no input itself; the page lays a link to the full map over it, below the credits, whose
 * own links stay reachable. Loaded lazily, only where WebGL works.
 */
import { Map as MapLibreMap, type GeoJSONSource } from 'maplibre-gl'
import { useEffect, useRef } from 'react'
import { useTranslation } from 'react-i18next'
import { toLngLatBounds, type BBox } from './geo'
import { addCredits, baseOptions, register } from './maplibre'
import { circleData, MAP_ACCENT, pointsData } from './overlay'
import './map.css'

type Props = {
  styleUrl: string
  /** What to fit in the frame. */
  bounds: BBox
  points: ReadonlyArray<{ lat: number; lon: number }>
  circle: { lat: number; lon: number; radiusM: number } | null
  /** The style did not load, or there is no WebGL after all: the page goes on without the map. */
  onFail: () => void
}

/** Closer than this a town is a blank: the bundled world map has no streets. */
const MAX_ZOOM = 9

export default function MiniMap({ styleUrl, bounds, points, circle, onFail }: Props) {
  const { t } = useTranslation()
  const container = useRef<HTMLDivElement>(null)
  const mapRef = useRef<{ map: MapLibreMap; ready: boolean } | null>(null)
  const latest = useRef({ bounds, points, circle, onFail })
  latest.current = { bounds, points, circle, onFail }

  useEffect(() => {
    const el = container.current
    if (!el) return
    register()
    let map: MapLibreMap
    try {
      map = new MapLibreMap({
        ...baseOptions(el, styleUrl, t('places.miniMap'), t),
        interactive: false,
        bounds: toLngLatBounds(latest.current.bounds),
        fitBoundsOptions: { padding: 32, maxZoom: MAX_ZOOM },
      })
    } catch {
      latest.current.onFail()
      return
    }
    addCredits(map)
    const state = { map, ready: false }
    mapRef.current = state
    map.on('load', () => {
      state.ready = true
      map.addSource('circle', { type: 'geojson', data: circleData(latest.current.circle, latest.current.circle?.radiusM ?? null) })
      map.addLayer({ id: 'circle', type: 'fill', source: 'circle', paint: { 'fill-color': MAP_ACCENT, 'fill-opacity': 0.18, 'fill-outline-color': MAP_ACCENT } })
      map.addSource('photos', { type: 'geojson', data: pointsData(latest.current.points) })
      map.addLayer({
        id: 'photos',
        type: 'circle',
        source: 'photos',
        paint: { 'circle-radius': 6, 'circle-color': MAP_ACCENT, 'circle-stroke-color': '#ffffff', 'circle-stroke-width': 2 },
      })
    })
    map.on('error', (event) => {
      if (!state.ready && !('sourceId' in event) && !map.isStyleLoaded()) latest.current.onFail()
    })
    return () => {
      mapRef.current = null
      map.remove()
    }
  }, [styleUrl, t])

  useEffect(() => {
    const state = mapRef.current
    if (!state?.ready) return
    void (state.map.getSource('photos') as GeoJSONSource | undefined)?.setData(pointsData(points))
    void (state.map.getSource('circle') as GeoJSONSource | undefined)?.setData(circleData(circle, circle?.radiusM ?? null))
  }, [points, circle])

  const { west, south, east, north } = bounds
  useEffect(() => {
    mapRef.current?.map.fitBounds(toLngLatBounds({ west, south, east, north }), { padding: 32, maxZoom: MAX_ZOOM, animate: false })
  }, [west, south, east, north])

  return <div ref={container} className="map-canvas" />
}
