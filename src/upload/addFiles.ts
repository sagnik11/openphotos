import type { Photo } from '../types'

export type SkipReason = 'not-image' | 'unreadable'
export type Skipped = { name: string; reason: SkipReason }
export type ReadResult = { photos: Photo[]; skipped: Skipped[] }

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

function readAsDataUrl(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result))
    reader.onerror = () => reject(reader.error ?? new Error('read failed'))
    reader.readAsDataURL(file)
  })
}

/**
 * Reads every image in `files`, waiting for all reads so the photos come back in
 * the order they were selected. Files that are not images, or that fail to read,
 * are reported in `skipped` instead of being dropped silently.
 */
export async function readFiles(files: File[]): Promise<ReadResult> {
  const results = await Promise.all(
    files.map(async (file): Promise<Photo | Skipped> => {
      if (!file.type.startsWith('image/')) return { name: file.name, reason: 'not-image' }
      try {
        return toPhoto(file, await readAsDataUrl(file))
      } catch {
        return { name: file.name, reason: 'unreadable' }
      }
    }),
  )
  const photos: Photo[] = []
  const skipped: Skipped[] = []
  for (const r of results) {
    if ('reason' in r) skipped.push(r)
    else photos.push(r)
  }
  return { photos, skipped }
}

function reasonText(reason: SkipReason, n: number) {
  if (reason === 'not-image') return n === 1 ? 'not an image' : 'not images'
  return 'could not be read'
}

/** e.g. "7 photos added, 3 skipped (not images)". */
export function summarize({ photos, skipped }: ReadResult): string {
  const added = `${photos.length || 'No'} ${photos.length === 1 ? 'photo' : 'photos'} added`
  if (!skipped.length) return added
  const counts = new Map<SkipReason, number>()
  skipped.forEach((s) => counts.set(s.reason, (counts.get(s.reason) ?? 0) + 1))
  const why =
    counts.size === 1
      ? reasonText(skipped[0].reason, skipped.length)
      : [...counts].map(([r, n]) => `${n} ${reasonText(r, n)}`).join(', ')
  return `${added}, ${skipped.length} skipped (${why})`
}
