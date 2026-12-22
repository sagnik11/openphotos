/**
 * What every map of the app shares (OP-045, OP-046): MapLibre's worker from this origin, the `pmtiles://` protocol
 * for the server's archives, a flat map without rotation, and the credits always open. Imported only by the lazy map
 * modules, so the main bundle carries none of MapLibre.
 */
import { AttributionControl, addProtocol, setWorkerUrl, type Map as MapLibreMap, type MapOptions } from 'maplibre-gl'
import 'maplibre-gl/dist/maplibre-gl.css'
import workerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?worker&url'
import { Protocol } from 'pmtiles'
import type { TFunction } from 'i18next'
import { CLUSTER_MAX_ZOOM } from './cluster'

let registered = false
/** Once per page: MapLibre's worker from this origin, and the `pmtiles://` protocol for the server's archives. */
export function register() {
  if (registered) return
  registered = true
  setWorkerUrl(workerUrl)
  addProtocol('pmtiles', new Protocol().tile)
}

export const reducedMotion = () => typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion: reduce)').matches

/** The options all maps have in common. `label` names the map for assistive technology. */
export function baseOptions(container: HTMLElement, style: string, label: string, t: TFunction) {
  const reduced = reducedMotion()
  return {
    container,
    style,
    attributionControl: false,
    maplibreLogo: false,
    // A flat map: no rotation or tilt, which only get in the way of finding photos.
    dragRotate: false,
    pitchWithRotate: false,
    touchPitch: false,
    maxPitch: 0,
    maxZoom: CLUSTER_MAX_ZOOM,
    reduceMotion: reduced,
    fadeDuration: reduced ? 0 : 300,
    locale: {
      'Map.Title': label,
      'NavigationControl.ZoomIn': t('map.zoomIn'),
      'NavigationControl.ZoomOut': t('map.zoomOut'),
      'AttributionControl.ToggleAttribution': t('map.attribution'),
    },
  } satisfies MapOptions
}

/** Always open: the ODbL asks for the OpenStreetMap credit to be visible (07 section 7). */
export function addCredits(map: MapLibreMap) {
  map.addControl(new AttributionControl({ compact: false }), 'bottom-right')
}
