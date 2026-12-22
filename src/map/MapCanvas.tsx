/**
 * The interactive map (OP-045): MapLibre GL JS (BSD-3-Clause) drawing the server's own vector tiles through the
 * `pmtiles` protocol (BSD-3-Clause), with the photos as clustered HTML markers on top. This module and everything it
 * imports load only on the map route (MapPage loads it with `lazy`), so the main bundle carries none of it.
 *
 * No third-party request: the style, the tiles (`/api/maps/*.pmtiles`, read with Range requests) and the glyphs come
 * from the server; the controls' icons are data: URLs in MapLibre's CSS. Under the CSP (no `blob:` workers, no eval)
 * MapLibre's worker is a bundled file on this origin, set with `setWorkerUrl` (docs/design/security.md, section 7).
 *
 * Markers are buttons, so they are focusable and named; the photos in view are also a plain list beside the map
 * (MapPage). Thumbnails load through the grid's `ThumbQueue`, a few at a time, only for markers on screen.
 */
import { AttributionControl, Map as MapLibreMap, Marker, NavigationControl, addProtocol, setWorkerUrl } from 'maplibre-gl'
import 'maplibre-gl/dist/maplibre-gl.css'
import workerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?worker&url'
import { Protocol } from 'pmtiles'
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties } from 'react'
import { createPortal } from 'react-dom'
import { useTranslation } from 'react-i18next'
import { ThumbQueue, type Rank } from '../grid/thumbQueue'
import { formatDate } from '../i18n/format'
import type { Photo } from '../types'
import { cx } from '../ui/cx'
import { PhotoClusters, type MapMarker } from './cluster'
import { normalizeBounds, padBBox, toLngLatBounds, type BBox, type Position } from './geo'
import type { Located } from './points'
import './map.css'

let registered = false
/** Once per page: MapLibre's worker from this origin, and the `pmtiles://` protocol for the server's archives. */
function register() {
  if (registered) return
  registered = true
  setWorkerUrl(workerUrl)
  addProtocol('pmtiles', new Protocol().tile)
}

export type Viewport = { bbox: BBox; zoom: number; center: { lat: number; lon: number } }
export type MapStart = { position: Position } | { bounds: BBox }
export type MapFailure = 'webgl' | 'style'

/** From this zoom on, a cluster shows its newest photo instead of a plain count. */
export const CLUSTER_THUMB_ZOOM = 8
/** Clicking a cluster zooms no further than this. */
const MAX_CLICK_ZOOM = 18

type Props = {
  styleUrl: string
  /** Where the map opens: the URL's position, or the bounds of the photos. Read once. */
  start: MapStart
  /** The photos to cluster, newest first. */
  points: readonly Located[]
  onViewport: (viewport: Viewport) => void
  onOpen: (id: string) => void
  onFail: (reason: MapFailure) => void
}

const reducedMotion = () => typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion: reduce)').matches

/** A thumbnail whose turn comes from the queue: requested when the marker mounts, dropped if it goes first. */
function useQueuedThumb(queue: ThumbQueue, id: string, url: string | null, rank: () => Rank) {
  const [src, setSrc] = useState<string | null>(null)
  const [loaded, setLoaded] = useState(false)
  const settled = useRef(false)
  const rankRef = useRef(rank)
  rankRef.current = rank
  useEffect(() => {
    if (!url) return
    settled.current = false
    setSrc(null)
    setLoaded(false)
    queue.want(id, rankRef.current(), () => setSrc(url))
    return () => {
      if (!settled.current) queue.cancel(id)
    }
  }, [queue, id, url])
  return {
    src,
    loaded,
    onLoad: () => {
      settled.current = true
      setLoaded(true)
      queue.done(id)
    },
    onError: () => {
      settled.current = true
      queue.done(id, false)
    },
  }
}

function MarkerThumb({ photo, queue, rank }: { photo: Photo; queue: ThumbQueue; rank: () => Rank }) {
  const media = photo.server
  const thumb = useQueuedThumb(queue, photo.id, media?.thumbUrl ?? null, rank)
  const style: CSSProperties = {
    backgroundColor: media?.color ?? undefined,
    backgroundImage: media?.placeholder ? `url("${media.placeholder}")` : undefined,
  }
  return (
    <span className="map-marker__thumb" style={style}>
      {thumb.src && <img src={thumb.src} alt="" decoding="async" className={thumb.loaded ? 'is-loaded' : undefined} onLoad={thumb.onLoad} onError={thumb.onError} />}
    </span>
  )
}

type MarkerProps = {
  marker: MapMarker
  zoom: number
  photo: Photo | undefined
  canExpand: boolean
  queue: ThumbQueue
  rank: () => Rank
  onActivate: (marker: MapMarker) => void
}

function MarkerButton({ marker, zoom, photo, canExpand, queue, rank, onActivate }: MarkerProps) {
  const { t } = useTranslation()
  if (marker.kind === 'photo') {
    const label = photo ? t('map.openPhoto', { name: photo.name, date: formatDate(photo.createdAt) }) : t('map.openPhotoUnnamed')
    return (
      <button type="button" className="map-marker map-marker--photo" aria-label={label} onClick={() => onActivate(marker)}>
        {photo && <MarkerThumb photo={photo} queue={queue} rank={rank} />}
      </button>
    )
  }
  const size = marker.count < 10 ? 's' : marker.count < 100 ? 'm' : 'l'
  const withThumb = zoom >= CLUSTER_THUMB_ZOOM && !!photo?.server?.thumbUrl
  const label = canExpand ? t('map.cluster', { count: marker.count }) : t('map.stack', { count: marker.count })
  return (
    <button
      type="button"
      className={cx('map-marker', 'map-marker--cluster', `map-marker--${size}`, withThumb && 'map-marker--thumb')}
      aria-label={label}
      onClick={() => onActivate(marker)}
    >
      {withThumb && photo && <MarkerThumb photo={photo} queue={queue} rank={rank} />}
      <span className="map-marker__count" aria-hidden="true">
        {marker.count}
      </span>
    </button>
  )
}

export default function MapCanvas({ styleUrl, start, points, onViewport, onOpen, onFail }: Props) {
  const { t } = useTranslation()
  const container = useRef<HTMLDivElement>(null)
  const mapRef = useRef<MapLibreMap | null>(null)
  const [view, setView] = useState<{ bbox: BBox; zoom: number } | null>(null)
  // Each marker is a MapLibre Marker around a host element; React renders the button into it with a portal.
  const hosts = useRef(new Map<string, { el: HTMLDivElement; marker: Marker | null }>())
  const queue = useMemo(() => new ThumbQueue({ maxInFlight: 6 }), [])
  useEffect(() => () => queue.dispose(), [queue])
  const latest = useRef({ onViewport, onOpen, onFail, start })
  latest.current = { onViewport, onOpen, onFail, start }

  useEffect(() => {
    const el = container.current
    if (!el) return
    register()
    const reduced = reducedMotion()
    const first = latest.current.start
    let map: MapLibreMap
    try {
      map = new MapLibreMap({
        container: el,
        style: styleUrl,
        ...('position' in first
          ? { center: [first.position.lon, first.position.lat] as [number, number], zoom: first.position.zoom }
          : { bounds: toLngLatBounds(first.bounds), fitBoundsOptions: { padding: 48, maxZoom: 13 } }),
        attributionControl: false,
        maplibreLogo: false,
        // A flat map: no rotation or tilt, which only get in the way of finding photos.
        dragRotate: false,
        pitchWithRotate: false,
        touchPitch: false,
        maxPitch: 0,
        reduceMotion: reduced,
        fadeDuration: reduced ? 0 : 300,
        locale: {
          'Map.Title': t('map.canvasLabel'),
          'NavigationControl.ZoomIn': t('map.zoomIn'),
          'NavigationControl.ZoomOut': t('map.zoomOut'),
          'AttributionControl.ToggleAttribution': t('map.attribution'),
        },
      })
    } catch {
      latest.current.onFail('webgl')
      return
    }
    map.touchZoomRotate.disableRotation()
    map.keyboard.disableRotation()
    map.addControl(new NavigationControl({ showCompass: false }), 'top-right')
    // Always open: the ODbL asks for the OpenStreetMap credit to be visible (07 section 7).
    map.addControl(new AttributionControl({ compact: false }), 'bottom-right')
    let loaded = false
    const report = () => {
      const b = map.getBounds()
      const bbox = normalizeBounds(b.getWest(), b.getSouth(), b.getEast(), b.getNorth())
      const c = map.getCenter()
      const zoom = map.getZoom()
      setView({ bbox, zoom })
      latest.current.onViewport({ bbox, zoom, center: { lat: c.lat, lon: c.lng } })
    }
    map.on('load', () => {
      loaded = true
      report()
    })
    map.on('moveend', () => loaded && report())
    map.on('error', (event) => {
      // Before the first frame, an error that is not a tile's (no source) means the style itself failed.
      if (!loaded && !('sourceId' in event) && !map.isStyleLoaded()) latest.current.onFail('style')
    })
    mapRef.current = map
    const current = hosts.current
    return () => {
      mapRef.current = null
      // A new map (another language) adds the markers again once it reports its view.
      for (const host of current.values()) {
        host.marker?.remove()
        host.marker = null
      }
      map.remove()
    }
  }, [styleUrl, t])

  const clusters = useMemo(() => new PhotoClusters(points.map((p, rank) => ({ id: p.id, lat: p.lat, lon: p.lon, rank }))), [points])
  const byId = useMemo(() => new Map(points.map((p) => [p.id, p.photo])), [points])
  const markers = useMemo(() => (view ? clusters.markers(padBBox(view.bbox, 0.1), view.zoom) : []), [clusters, view])

  const hostFor = (key: string) => {
    let host = hosts.current.get(key)
    if (!host) {
      const el = document.createElement('div')
      el.className = 'map-marker-host'
      host = { el, marker: null }
      hosts.current.set(key, host)
    }
    return host.el
  }
  useLayoutEffect(() => {
    const map = mapRef.current
    const keep = new Set(markers.map((m) => m.key))
    for (const [key, host] of hosts.current) {
      if (!keep.has(key)) {
        host.marker?.remove()
        hosts.current.delete(key)
      }
    }
    if (!map) return
    for (const m of markers) {
      const host = hosts.current.get(m.key)
      if (!host) continue
      host.marker ??= new Marker({ element: host.el, anchor: 'center' }).setLngLat([m.lon, m.lat]).addTo(map)
      host.marker.setLngLat([m.lon, m.lat])
    }
  }, [markers])
  useEffect(() => {
    const current = hosts.current
    return () => {
      for (const host of current.values()) host.marker?.remove()
      current.clear()
    }
  }, [])

  const activate = useCallback(
    (m: MapMarker) => {
      if (m.kind === 'photo') return latest.current.onOpen(m.id)
      const map = mapRef.current
      // Photos at one spot never split: open the newest; the list beside the map has the rest.
      if (!map || !clusters.canExpand(m.clusterId)) return latest.current.onOpen(m.topId)
      const zoom = Math.min(clusters.expansionZoom(m.clusterId), MAX_CLICK_ZOOM)
      map.easeTo({ center: [m.lon, m.lat], zoom, animate: !reducedMotion() })
    },
    [clusters],
  )

  const zoom = view?.zoom ?? 0
  return (
    <div ref={container} className="map-canvas">
      {markers.map((m) => {
        const rank = () => {
          const point = mapRef.current?.project([m.lon, m.lat])
          return { top: point?.y ?? 0, left: point?.x ?? 0 }
        }
        return createPortal(
          <MarkerButton
            marker={m}
            zoom={zoom}
            photo={byId.get(m.kind === 'photo' ? m.id : m.topId)}
            canExpand={m.kind === 'cluster' ? clusters.canExpand(m.clusterId) : false}
            queue={queue}
            rank={rank}
            onActivate={activate}
          />,
          hostFor(m.key),
          m.key,
        )
      })}
    </div>
  )
}
