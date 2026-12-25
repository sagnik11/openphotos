import { postJson } from '../api/http'
import type { AlbumSidecar, Facts, Location, TakenAt } from './sidecars'

/**
 * The import routes (OP-064, server/README.md "Import"). The photos themselves go through the normal uploads; these put
 * back what the sidecars say. Every call only adds, so any of them can be repeated.
 */
export type PhotoFacts = { assetId: string; favorite?: true; takenAt?: TakenAt; location?: Location; locationRemoved?: true; tags?: string[] }

export type AlbumPart = {
  exportedId: string
  name: string
  createdAt: string | null
  /** An asset id. */
  cover: string | null
  photos: { assetId: string; position: string | null; addedAt: string | null; tie: number }[]
}

export type ImportApi = {
  /** Which of these SHA-256 hashes the library has, with their asset ids (at most `HASHES`). */
  known: (sha256: string[], signal: AbortSignal) => Promise<Record<string, string>>
  photos: (photos: PhotoFacts[], signal: AbortSignal) => Promise<unknown>
  album: (album: AlbumPart, signal: AbortSignal) => Promise<unknown>
}

/** The server's limits (`api/uploads.py`, `api/imports.py`). A photo batch stays below its limit to be quick. */
export const HASHES = 1000
export const PHOTO_BATCH = 200
export const ALBUM_BATCH = 1000

export const importApi: ImportApi = {
  known: async (sha256, signal) => (await postJson<{ known: Record<string, string> }>('/api/uploads/check', { sha256 }, { signal })).known,
  photos: (photos, signal) => postJson('/api/imports/photos', { photos }, { signal }),
  album: (album, signal) => postJson('/api/imports/albums', album, { signal }),
}

/** Null when there is nothing to put back. */
export function factsFor(assetId: string, facts: Facts): PhotoFacts | null {
  const { favorite, takenAt, location, locationRemoved, tags } = facts
  if (!favorite && !takenAt && !location && !locationRemoved && !tags.length) return null
  return {
    assetId,
    ...(favorite && { favorite }),
    ...(takenAt && { takenAt }),
    ...(location && { location }),
    ...(locationRemoved && { locationRemoved }),
    ...(tags.length > 0 && { tags }),
  }
}

/** The requests for one album: the first makes it, each brings some of its photos. */
export function albumParts(album: AlbumSidecar, assetOf: (sha256: string) => string | undefined): AlbumPart[] {
  const photos = album.photos.flatMap(({ sha256, ...member }) => {
    const assetId = assetOf(sha256)
    return assetId ? [{ assetId, ...member }] : []
  })
  const { id: exportedId, name, createdAt } = album
  const parts: AlbumPart[] = []
  do parts.push({ exportedId, name, createdAt, cover: null, photos: photos.splice(0, ALBUM_BATCH) })
  while (photos.length > 0)
  // The server takes a cover only from the photos in the album, so it comes with the last of them.
  parts.at(-1)!.cover = (album.cover && assetOf(album.cover)) ?? null
  return parts
}
