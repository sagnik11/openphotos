import type { Photo } from '../types'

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

/** Shares the image file where the browser allows it, otherwise downloads it. */
export async function sharePhoto(photo: Photo): Promise<ShareOutcome> {
  const file = photoToFile(photo)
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
