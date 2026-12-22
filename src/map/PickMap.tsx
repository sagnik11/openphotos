/**
 * A map to choose a position on (OP-046, OP-047): a click puts the pin there, dragging moves it, and with the
 * keyboard the arrow keys move the map and "Put the pin in the middle" sets it. The search and the coordinate fields
 * beside it (`LocationPicker`) do the same without a map. Loaded lazily, only where WebGL works.
 */
import { Map as MapLibreMap, Marker, NavigationControl, type GeoJSONSource } from 'maplibre-gl'
import { useEffect, useRef } from 'react'
import { useTranslation } from 'react-i18next'
import type { LatLon } from '../places/position'
import { Button } from '../ui/Button'
import { containsPoint, normalizeBounds, toLngLatBounds, wrapEast, type BBox } from './geo'
import { addCredits, baseOptions, reducedMotion, register } from './maplibre'
import { circleBounds, circleData, MAP_ACCENT } from './overlay'
import './map.css'

type Props = {
  styleUrl: string
  value: LatLon | null
  /** Draws a circle of this radius around the pin. */
  radiusM: number | null
  /** What to show at first when there is no pin. */
  start: BBox
  onPick: (value: LatLon) => void
  onFail: () => void
}

/** How close the map goes to a new pin; the bundled world map shows little beyond. */
const PIN_ZOOM = 8
const frameOf = (value: LatLon, radiusM: number | null) => toLngLatBounds(circleBounds(value, radiusM ?? 5000))

export default function PickMap({ styleUrl, value, radiusM, start, onPick, onFail }: Props) {
  const { t } = useTranslation()
  const container = useRef<HTMLDivElement>(null)
  const mapRef = useRef<{ map: MapLibreMap; ready: boolean; pin: Marker | null } | null>(null)
  const latest = useRef({ value, radiusM, start, onPick, onFail })
  latest.current = { value, radiusM, start, onPick, onFail }

  useEffect(() => {
    const el = container.current
    if (!el) return
    register()
    const first = latest.current
    let map: MapLibreMap
    try {
      const options = baseOptions(el, styleUrl, t('picker.map'), t)
      map = new MapLibreMap({
        ...options,
        locale: { ...options.locale, 'Marker.Title': t('picker.pin') },
        bounds: first.value ? frameOf(first.value, first.radiusM) : toLngLatBounds(first.start),
        fitBoundsOptions: { padding: 40, maxZoom: first.value ? PIN_ZOOM + 2 : PIN_ZOOM },
      })
    } catch {
      first.onFail()
      return
    }
    map.touchZoomRotate.disableRotation()
    map.keyboard.disableRotation()
    map.addControl(new NavigationControl({ showCompass: false }), 'top-right')
    addCredits(map)
    const state = { map, ready: false, pin: null as Marker | null }
    mapRef.current = state
    map.on('load', () => {
      state.ready = true
      map.addSource('circle', { type: 'geojson', data: circleData(latest.current.value, latest.current.radiusM) })
      map.addLayer({ id: 'circle', type: 'fill', source: 'circle', paint: { 'fill-color': MAP_ACCENT, 'fill-opacity': 0.2, 'fill-outline-color': MAP_ACCENT } })
    })
    map.on('click', (event) => latest.current.onPick(position(event.lngLat)))
    map.on('error', (event) => {
      if (!state.ready && !('sourceId' in event) && !map.isStyleLoaded()) latest.current.onFail()
    })
    return () => {
      mapRef.current = null
      state.pin?.remove()
      map.remove()
    }
  }, [styleUrl, t])

  const shownRadius = useRef(radiusM)
  const lat = value?.lat
  const lon = value?.lon
  useEffect(() => {
    const state = mapRef.current
    if (!state) return
    const at = lat === undefined || lon === undefined ? null : { lat, lon }
    if (state.ready) void (state.map.getSource('circle') as GeoJSONSource | undefined)?.setData(circleData(at, radiusM))
    if (!at) {
      state.pin?.remove()
      state.pin = null
      return
    }
    if (!state.pin) {
      const pin = new Marker({ draggable: true, color: MAP_ACCENT }).setLngLat([at.lon, at.lat]).addTo(state.map)
      pin.on('dragend', () => latest.current.onPick(position(pin.getLngLat())))
      state.pin = pin
    }
    state.pin.setLngLat([at.lon, at.lat])
    // A pin set by the search or the fields may be out of sight; one set on the map is where the user is looking.
    // A new radius shows its whole circle.
    const resized = radiusM !== null && radiusM !== shownRadius.current
    shownRadius.current = radiusM
    if (resized) {
      state.map.fitBounds(frameOf(at, radiusM), { padding: 40, maxZoom: Math.max(state.map.getZoom(), PIN_ZOOM), animate: !reducedMotion() })
      return
    }
    const b = state.map.getBounds()
    if (!containsPoint(normalizeBounds(b.getWest(), b.getSouth(), b.getEast(), b.getNorth()), at.lat, at.lon)) {
      state.map.easeTo({ center: [at.lon, at.lat], zoom: Math.max(state.map.getZoom(), PIN_ZOOM), animate: !reducedMotion() })
    }
  }, [lat, lon, radiusM, styleUrl, t])

  return (
    <>
      <div className="map-stage pick-map">
        <div ref={container} className="map-canvas" />
      </div>
      <Button
        variant="ghost"
        onClick={() => {
          const map = mapRef.current?.map
          if (map) onPick(position(map.getCenter()))
        }}
      >
        {t('picker.useCentre')}
      </Button>
    </>
  )
}

/** A position of the map, which runs on past 180°, as the server takes it: six decimals are about 0.1 m. */
function position(at: { lat: number; lng: number }): LatLon {
  const round = (v: number) => Math.round(v * 1e6) / 1e6
  return { lat: round(at.lat), lon: round(wrapEast(at.lng)) }
}
