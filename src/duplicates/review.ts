/** Reviewing photos that look alike (server/README.md, "Similar photos"): the two requests, and which one to suggest. */
import { getJson, postJson } from '../api/http'
import type { Photo } from '../types'

export type SimilarGroups = {
  /** Ids of photos that look alike: the latest group first, the oldest photo of a group first. */
  groups: string[][]
  /** How many wait for a review, also when not all are in this answer. */
  totalGroups: number
  totalPhotos: number
  /** Photos that were compared, and those that are not processed yet. */
  compared: number
  waiting: number
}

export type DuplicatesApi = {
  list(signal?: AbortSignal): Promise<SimilarGroups>
  /** Moves `trash` to the Trash and remembers that `keep` were kept together; all or nothing. */
  resolve(keep: string[], trash: string[]): Promise<void>
}

export const duplicatesApi: DuplicatesApi = {
  list: (signal) => getJson<SimilarGroups>('/api/duplicates', { signal }),
  resolve: (keep, trash) => postJson('/api/duplicates/resolve', { keep, trash }).then(() => undefined),
}

const pixels = (p: Photo) => (p.server?.width ?? 0) * (p.server?.height ?? 0)
const withRaw = (p: Photo) => Number(!!p.server && (p.server.isRaw || p.server.pair !== null))

/**
 * The photo to suggest keeping: a favorite, else the one with the most pixels, else one with a RAW file, else the
 * largest file (of the same size in pixels, the sharper picture usually takes more bytes), else the first. Only a
 * suggestion: nobody has looked at the faces.
 */
export function suggestBest(photos: readonly Photo[]): Photo | undefined {
  const better = (a: Photo, b: Photo) =>
    Number(b.favorite) - Number(a.favorite) ||
    pixels(b) - pixels(a) ||
    withRaw(b) - withRaw(a) ||
    (b.server?.bytes ?? 0) - (a.server?.bytes ?? 0)
  return [...photos].sort(better)[0]
}
