import { thumbHashToDataURL } from 'thumbhash'
import type { AlbumSummary, Photo } from '../types'
import type { AlbumRow, AssetRow, TrashRow } from './api'

const cache = new Map<string, string | null>()
const CACHE_LIMIT = 5000

/** Decodes a base64 ThumbHash into a small PNG data URL (the CSP allows `img-src data:`). Null when invalid. */
export function placeholderFor(thumbhash: string | null | undefined): string | null {
  if (!thumbhash) return null
  const hit = cache.get(thumbhash)
  if (hit !== undefined) return hit
  let url: string | null = null
  try {
    const bin = atob(thumbhash)
    const bytes = new Uint8Array(bin.length)
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i)
    url = bytes.length >= 5 ? thumbHashToDataURL(bytes) : null
  } catch {
    url = null
  }
  if (cache.size >= CACHE_LIMIT) cache.clear()
  cache.set(thumbhash, url)
  return url
}

export const mediaUrl = (id: string, variant: string, version?: string | null) =>
  `/api/assets/${encodeURIComponent(id)}/${variant}${version ? `?v=${encodeURIComponent(version)}` : ''}`

/** Types every target browser displays in an <img>; anything else (HEIC, RAW, TIFF) needs the preview. */
const BROWSER_IMAGES = new Set(['image/jpeg', 'image/png', 'image/webp', 'image/gif', 'image/avif'])
export const browserCanShow = (mime: string) => BROWSER_IMAGES.has(mime.toLowerCase())

/** "IMG_0001.jpg" -> "IMG_0001", as the browser-only library names photos. */
export const baseName = (fileName: string) => fileName.replace(/\.[^.]+$/, '') || fileName

/** The capture wall clock as written, shown as is (parsed as local time so formatting does not shift it). */
function capturedAt(row: AssetRow): number {
  const local = row.takenAt.local ? Date.parse(row.takenAt.local) : NaN
  if (!Number.isNaN(local)) return local
  const uploaded = Date.parse(row.uploadedAt)
  return Number.isNaN(uploaded) ? 0 : uploaded
}

export function rowToPhoto(row: AssetRow | TrashRow): Photo {
  const v = row.variants
  // Sized thumbnails (short edge 200 and 400) for 1x and 2x screens; `thumb` for photos the server has not
  // regenerated yet, which list no thumb_s.
  const small = v.thumb_s ? mediaUrl(row.id, 'thumb_s', v.thumb_s) : null
  const medium = v.thumb_m ? mediaUrl(row.id, 'thumb_m', v.thumb_m) : null
  const thumbUrl = small ?? (v.thumb ? mediaUrl(row.id, 'thumb', v.thumb) : null)
  const thumbSrcSet = small && medium ? `${small} 1x, ${medium} 2x` : null
  const thumbhash = row.thumbhash
  return {
    id: row.id,
    name: baseName(row.fileName),
    url: thumbUrl ?? '',
    createdAt: capturedAt(row),
    favorite: row.favorite,
    album: '',
    server: {
      kind: row.kind,
      fileName: row.fileName,
      mime: row.mime,
      isRaw: row.isRaw,
      pair: row.pair
        ? {
            id: row.pair.id,
            fileName: row.pair.fileName,
            mime: row.pair.mime,
            isRaw: row.pair.isRaw,
            downloadUrl: `${mediaUrl(row.pair.id, 'original')}?download=1`,
          }
        : null,
      rev: row.rev,
      bytes: row.bytes ?? null,
      cameraMake: row.cameraMake ?? null,
      cameraModel: row.cameraModel ?? null,
      uploadedAt: row.uploadedAt,
      takenAt: row.takenAt,
      takenAtOriginal: row.takenAtOriginal ?? null,
      location: row.location ?? null,
      sortKey: row.sortKey,
      width: row.width,
      height: row.height,
      durationMs: row.durationMs,
      // Decoded when a tile first shows it, not for every row fetched: the timeline fetches rows 500 at a time,
      // and decoding all their ThumbHashes at once would be a long task while scrolling.
      get placeholder() {
        return placeholderFor(thumbhash)
      },
      color: row.color,
      status: row.previewStatus,
      error: row.previewError,
      videoStatus: row.videoStatus,
      thumbUrl,
      thumbSrcSet,
      thumbMediumUrl: medium,
      previewUrl: v.preview ? mediaUrl(row.id, 'preview', v.preview) : null,
      tilesUrl: v.tiles ? mediaUrl(row.id, 'tiles/manifest', v.tiles) : null,
      originalUrl: mediaUrl(row.id, 'original', v.original),
      downloadUrl: `${mediaUrl(row.id, 'original')}?download=1`,
      videoUrl: v.video ? mediaUrl(row.id, 'video', v.video) : null,
      posterUrl: v.poster ? mediaUrl(row.id, 'poster', v.poster) : null,
      ownerName: row.mine === false ? (row.ownerName ?? '') : null,
      trash: 'trashedAt' in row ? { trashedAt: row.trashedAt, purgeAt: row.purgeAt, daysRemaining: row.daysRemaining } : null,
    },
  }
}

export function albumToSummary(album: AlbumRow): AlbumSummary {
  return {
    id: album.id,
    name: album.name,
    count: album.count,
    coverUrl: album.cover ? (album.cover.thumb ? mediaUrl(album.cover.assetId, 'thumb', album.cover.thumb) : null) : null,
    role: album.role ?? 'owner',
    ownerName: album.ownerName ?? null,
    sharedWith: album.sharedWith ?? 0,
    sharedAt: album.sharedAt ?? null,
  }
}

/** Timeline order: newer sort key first, then the larger id. Negative when `a` comes first. */
export function compareRows(a: Photo, b: Photo): number {
  const ka = a.server?.sortKey ?? ''
  const kb = b.server?.sortKey ?? ''
  if (ka !== kb) return ka < kb ? 1 : -1
  return a.id === b.id ? 0 : a.id < b.id ? 1 : -1
}
