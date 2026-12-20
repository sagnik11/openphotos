import type { Photo } from '../types'

function toPhoto(file: File, url: string): Photo {
  return {
    id: crypto.randomUUID(),
    name: file.name.replace(/\.[^.]+$/, ''),
    url,
    createdAt: file.lastModified || Date.now(),
    favorite: false,
    album: 'Imports',
  }
}

/**
 * Reads every image in `files` and hands each resulting photo to `onPhoto`.
 * Returns the number of files received (including skipped non-images).
 */
export function addFiles(
  files: FileList | null,
  onPhoto: (photo: Photo) => void,
): number {
  if (!files?.length) return 0
  Array.from(files).forEach((file) => {
    if (!file.type.startsWith('image/')) return
    const reader = new FileReader()
    reader.onload = () => onPhoto(toPhoto(file, String(reader.result)))
    reader.readAsDataURL(file)
  })
  return files.length
}
