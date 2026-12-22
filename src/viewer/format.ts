/**
 * Formatting for the viewer's info panel (OP-039). Numbers go through `Intl` in the active locale; the words are in
 * the message catalogue (viewer.info.*).
 */
import { formatNumber } from '../i18n/format'

/** How the capture date was found, grouped as the panel names it (server `taken_at_source`, server/README.md "Capture date"). */
export type DateSourceKind = 'camera' | 'video' | 'gps' | 'filename' | 'file' | 'upload' | 'user' | 'unknown'

export function dateSourceKind(source: string | null | undefined): DateSourceKind {
  switch (source) {
    case 'exif':
    case 'exif-no-tz':
    case 'exif-other':
    case 'xmp':
    case 'iptc':
      return 'camera'
    case 'video-meta':
      return 'video'
    case 'gps':
      return 'gps'
    case 'filename':
      return 'filename'
    case 'file-mtime':
      return 'file'
    case 'upload-time':
      return 'upload'
    case 'user':
      return 'user'
    default:
      return 'unknown'
  }
}

/** "UTC+05:30", "UTC−03:00", "UTC" */
export function formatOffset(minutes: number): string {
  if (minutes === 0) return 'UTC'
  const sign = minutes > 0 ? '+' : '−'
  const abs = Math.abs(minutes)
  return `UTC${sign}${String(Math.floor(abs / 60)).padStart(2, '0')}:${String(abs % 60).padStart(2, '0')}`
}

/** "1/250 s" below a second (rounded to the usual stops), "2 s" or "0.5 s" otherwise. */
export function formatShutter(seconds: number): string {
  if (seconds <= 0) return ''
  if (seconds < 0.3) return `1/${formatNumber(Math.round(1 / seconds))} s`
  return `${formatNumber(seconds, { maximumFractionDigits: 1 })} s`
}

export const formatAperture = (f: number) => `f/${formatNumber(f, { maximumFractionDigits: 1 })}`

export const formatFocal = (mm: number) => `${formatNumber(mm, { maximumFractionDigits: 1 })} mm`

/** Megapixels with one decimal: 6000 x 4000 is 24.0. */
export const megapixels = (width: number, height: number) => formatNumber((width * height) / 1e6, { minimumFractionDigits: 1, maximumFractionDigits: 1 })

/** "48.85840° N, 2.29450° E" */
export function formatCoordinates(lat: number, lon: number): string {
  const part = (v: number, pos: string, neg: string) => `${formatNumber(Math.abs(v), { minimumFractionDigits: 5, maximumFractionDigits: 5 })}° ${v >= 0 ? pos : neg}`
  return `${part(lat, 'N', 'S')}, ${part(lon, 'E', 'W')}`
}

/** The upper-case extension of a file name ("DSC_1.NEF" -> "NEF"), or "" without one. */
export const extensionOf = (fileName: string) => /\.([^.]+)$/.exec(fileName)?.[1]?.toUpperCase() ?? ''
