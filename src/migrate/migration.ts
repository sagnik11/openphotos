/**
 * Moving a 0.1.0 browser-only library to the server (OP-030).
 *
 * The photos in localStorage go through the ordinary upload queue (so they are hashed, resumable and deduplicated
 * by SHA-256 like any other file), named and dated as they were. Once uploaded, favorites are set and each local
 * album becomes a server album of the same name (an existing one with that name is reused). Running it again is
 * harmless: the uploads come back as duplicates of the same assets, favorites are idempotent, and adding to an
 * album ignores members it already has. The local copy is cleared only when the user asks, after every photo made it.
 */
import { photoToFile } from '../share/sharePhoto'
import type { LibraryApi } from '../store/api'
import { localStorageStore, STORAGE_KEY } from '../store/library'
import type { Photo } from '../types'
import type { UploadEngine, UploadItemView } from '../upload/engine'
import { filterUploadable } from '../upload/files'

export const MIGRATION_KEY = 'openphotos.migration'

/** dismissed: "Not now" (re-openable from Account); done: everything uploaded; cleared: local copy removed. */
export type MigrationMark = 'dismissed' | 'done' | 'cleared'

export type MigrationProgress = { total: number; finished: number }

export type MigrationResult = {
  total: number
  /** Uploaded now, or already on the server (duplicates). */
  uploaded: number
  /** Could not be uploaded (failed, cancelled, or a file the server does not take). */
  failed: number
  /** Uploaded, but a favorite or an album could not be set (running again finishes it). */
  incomplete: boolean
}

export type MigrationDeps = {
  engine: Pick<UploadEngine, 'add' | 'subscribe' | 'getSnapshot'>
  api: Pick<LibraryApi, 'setFavorite' | 'albums' | 'createAlbum' | 'addToAlbum'>
}

// --- the local library and the prompt's state --------------------------------------------------------------------

export function localPhotos(): Photo[] {
  return localStorageStore.load()
}

const listeners = new Set<() => void>()
let version = 0

function changed() {
  version++
  for (const listener of [...listeners]) listener()
}

export const migrationSignal = {
  subscribe(listener: () => void) {
    listeners.add(listener)
    return () => void listeners.delete(listener)
  },
  getVersion: () => version,
}

export function migrationMark(): MigrationMark | null {
  try {
    const value = localStorage.getItem(MIGRATION_KEY)
    return value === 'dismissed' || value === 'done' || value === 'cleared' ? value : null
  } catch {
    return null
  }
}

export function setMigrationMark(mark: MigrationMark | null) {
  try {
    if (mark) localStorage.setItem(MIGRATION_KEY, mark)
    else localStorage.removeItem(MIGRATION_KEY)
  } catch {
    // Storage refused: the prompt shows again next time, which is harmless.
  }
  changed()
}

/** The Account page's "Upload them now": shows the prompt again. */
export function reopenMigration() {
  setMigrationMark(null)
}

/** Removes the browser-only library (after a complete migration, when the user agrees). */
export function clearLocalLibrary() {
  try {
    localStorage.removeItem(STORAGE_KEY)
  } catch {
    // Nothing else to do; the prompt reports success either way.
  }
  setMigrationMark('cleared')
}

// --- running it ---------------------------------------------------------------------------------------------------

const FINAL = new Set(['done', 'duplicate', 'failed', 'interrupted'])

/** A File carrying the photo's name and date (the server falls back to lastModified for the capture date). */
function toFile(photo: Photo): File | null {
  try {
    const file = photoToFile(photo)
    return new File([file], file.name, { type: file.type, lastModified: photo.createdAt || Date.now() })
  } catch {
    return null
  }
}

/** Waits until every one of `files` has finished in the queue; resolves file -> asset id (null: not uploaded). */
function settle(engine: MigrationDeps['engine'], files: File[], onProgress: (finished: number) => void) {
  return new Promise<Map<File, string | null>>((resolve) => {
    const check = () => {
      const byFile = new Map<File, UploadItemView>()
      for (const item of engine.getSnapshot().items) if (item.file) byFile.set(item.file, item)
      const outcome = new Map<File, string | null>()
      for (const file of files) {
        const item = byFile.get(file)
        if (!item) {
          // Cancelled and cleared from the list: not uploaded.
          outcome.set(file, null)
        } else if (FINAL.has(item.state)) {
          outcome.set(file, item.state === 'done' || item.state === 'duplicate' ? item.assetId : null)
        }
      }
      onProgress(outcome.size)
      if (outcome.size === files.length) {
        stop()
        resolve(outcome)
      }
    }
    const stop = engine.subscribe(check)
    check()
  })
}

export async function runMigration(
  photos: Photo[],
  deps: MigrationDeps,
  onProgress: (progress: MigrationProgress) => void = () => {},
): Promise<MigrationResult> {
  const total = photos.length
  const files = new Map<File, Photo>()
  for (const photo of photos) {
    const file = toFile(photo)
    if (file) files.set(file, photo)
  }
  const { accepted } = filterUploadable([...files.keys()])
  const queued = accepted.map((input) => (input instanceof File ? input : input.file))
  onProgress({ total, finished: 0 })
  deps.engine.add(queued)
  const outcome = await settle(deps.engine, queued, (finished) => onProgress({ total, finished }))

  const assetOf = new Map<Photo, string>()
  for (const [file, assetId] of outcome) {
    const photo = files.get(file)
    if (photo && assetId) assetOf.set(photo, assetId)
  }

  // Favorites, then albums. A failure here leaves the photos uploaded; running again finishes the job.
  let organizeFailed = 0
  for (const [photo, assetId] of assetOf) {
    if (!photo.favorite) continue
    try {
      await deps.api.setFavorite(assetId, true)
    } catch {
      organizeFailed++
    }
  }
  const byAlbum = new Map<string, string[]>()
  for (const [photo, assetId] of assetOf) {
    const name = photo.album.trim().slice(0, 200)
    if (!name) continue
    byAlbum.set(name, [...(byAlbum.get(name) ?? []), assetId])
  }
  if (byAlbum.size) {
    try {
      const existing = new Map((await deps.api.albums()).map((a) => [a.name, a.id]))
      for (const [name, ids] of byAlbum) {
        try {
          const id = existing.get(name)
          if (id) await deps.api.addToAlbum(id, ids)
          else await deps.api.createAlbum(name, ids)
        } catch {
          organizeFailed++
        }
      }
    } catch {
      organizeFailed++
    }
  }

  const uploaded = assetOf.size
  const failed = total - uploaded
  if (failed === 0 && organizeFailed === 0) setMigrationMark('done')
  return { total, uploaded, failed, incomplete: organizeFailed > 0 }
}
