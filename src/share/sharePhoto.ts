import type { Photo, ServerMedia } from '../types'

export type ShareOutcome = 'shared' | 'downloaded' | 'cancelled'

const EXT: Record<string, string> = { 'image/jpeg': 'jpg', 'image/svg+xml': 'svg' }

export function dataUrlToBlob(dataUrl: string): Blob {
  const comma = dataUrl.indexOf(',')
  const meta = dataUrl.slice(5, comma)
  const body = dataUrl.slice(comma + 1)
  const type = meta.split(';')[0] || 'application/octet-stream'
  if (!meta.endsWith(';base64')) return new Blob([decodeURIComponent(body)], { type })
  const bin = atob(body)
  const bytes = new Uint8Array(bin.length)
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i)
  return new Blob([bytes], { type })
}

export function photoToFile(photo: Photo): File {
  const blob = dataUrlToBlob(photo.url)
  const ext = EXT[blob.type] ?? blob.type.split('/')[1] ?? 'bin'
  return new File([blob], `${photo.name}.${ext}`, { type: blob.type })
}

function download(file: File) {
  const url = URL.createObjectURL(file)
  const a = document.createElement('a')
  a.href = url
  a.download = file.name
  document.body.appendChild(a)
  a.click()
  a.remove()
  // Revoking synchronously can cancel the download in Firefox and Safari.
  setTimeout(() => URL.revokeObjectURL(url), 30_000)
}

/** A server photo's original file, fetched (same origin, so the session cookie goes along). */
async function fetchOriginal(photo: Photo & { server: ServerMedia }): Promise<File> {
  const media = photo.server
  const response = await fetch(media.originalUrl, { credentials: 'same-origin' })
  if (!response.ok) throw new Error(`original: HTTP ${response.status}`)
  const blob = await response.blob()
  return new File([blob], media.fileName, { type: blob.type || media.mime })
}

/** Shares the image file where the browser allows it, otherwise downloads it. */
export async function sharePhoto(photo: Photo): Promise<ShareOutcome> {
  const file = photo.server ? await fetchOriginal({ ...photo, server: photo.server }) : photoToFile(photo)
  if (typeof navigator.share === 'function' && navigator.canShare?.({ files: [file] })) {
    try {
      await navigator.share({ files: [file], title: photo.name })
      return 'shared'
    } catch (e) {
      if (e instanceof DOMException && e.name === 'AbortError') return 'cancelled'
      throw e
    }
  }
  download(file)
  return 'downloaded'
}
