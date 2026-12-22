import { useEffect, useState } from 'react'
import { getJson } from '../api/http'
import type { Place } from '../places/api'
import type { AssetRow } from '../store/api'
import { mediaUrl } from '../store/rows'

/**
 * `GET /api/assets/{id}` (server/README.md, "Library API"): what the info panel and the RAW toggle need beyond the
 * listing row. `metadata` and `albums` are OP-039 additions; an older server leaves them out, and the panel then
 * shows what it has.
 */
export type AssetDetail = {
  id: string
  fileName: string
  mime: string
  kind: 'photo' | 'video'
  isRaw: boolean
  pairedWith: string | null
  bytes: number
  width: number | null
  height: number | null
  durationMs: number | null
  previewStatus: string | null
  /** `image`, `embedded` (a RAW's camera JPEG) or `demosaic` (developed from the RAW by the server). */
  previewSource: string | null
  variants: Record<string, { etag: string; size: number; mime: string; version: string }>
  row: AssetRow
  metadata?: AssetMetadata | null
  albums?: Array<{ id: string; name: string }> | null
  /**
   * Where it was taken (OP-046); null without a location or a named place there, and for another person's photo unless
   * they included its location (OP-063). The custom names and personal places are always the user's own.
   */
  place?: Place | null
  personalPlaces?: Array<{ id: string; name: string }>
  /** The user set or removed the location (OP-047); `original` is what the file says. Never on someone else's photo. */
  locationEdit?: { original: { lat: number; lon: number } | null } | null
}

export type AssetMetadata = {
  cameraMake: string | null
  cameraModel: string | null
  lens: string | null
  exposureTimeS: number | null
  fNumber: number | null
  iso: number | null
  focalLengthMm: number | null
  focalLength35mm: number | null
  latitude: number | null
  longitude: number | null
  altitude: number | null
}

const cache = new Map<string, AssetDetail>()
const CACHE_LIMIT = 50

/** The detail of one asset, fetched once per revision (an edit bumps `rev`, so a corrected date is fetched again). */
export function useAssetDetail(id: string | null, rev: number | undefined): { detail: AssetDetail | null; failed: boolean } {
  const key = id ? `${id}@${rev ?? ''}` : null
  const [state, setState] = useState<{ key: string | null; detail: AssetDetail | null; failed: boolean }>(() => ({
    key,
    detail: key ? (cache.get(key) ?? null) : null,
    failed: false,
  }))
  useEffect(() => {
    if (!key || !id) return
    const hit = cache.get(key)
    if (hit) {
      setState({ key, detail: hit, failed: false })
      return
    }
    const controller = new AbortController()
    getJson<AssetDetail>(`/api/assets/${encodeURIComponent(id)}`, { signal: controller.signal }).then(
      (detail) => {
        if (cache.size >= CACHE_LIMIT) cache.delete(cache.keys().next().value!)
        cache.set(key, detail)
        setState({ key, detail, failed: false })
      },
      () => {
        if (!controller.signal.aborted) setState({ key, detail: null, failed: true })
      },
    )
    return () => controller.abort()
  }, [id, key])
  if (state.key !== key) return { detail: key ? (cache.get(key) ?? null) : null, failed: false }
  return { detail: state.detail, failed: state.failed }
}

/** The preview and tiles of another asset (the RAW of a pair), from its detail. */
export function mediaOf(detail: AssetDetail) {
  const v = detail.variants
  return {
    previewUrl: v.preview ? mediaUrl(detail.id, 'preview', v.preview.version) : null,
    tilesUrl: v.tiles ? mediaUrl(detail.id, 'tiles/manifest', v.tiles.version) : null,
    thumbUrl: v.thumb_m ? mediaUrl(detail.id, 'thumb_m', v.thumb_m.version) : v.thumb ? mediaUrl(detail.id, 'thumb', v.thumb.version) : null,
  }
}

/** Forgets what was fetched: another person's location settings may have changed, or a test starts over. */
export function clearDetailCache() {
  cache.clear()
}
