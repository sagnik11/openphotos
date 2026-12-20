import { useCallback, useEffect, useState } from 'react'
import { i18n } from '../i18n'
import type { Photo } from '../types'

/**
 * Persistence boundary for the photo library. The only implementation today is
 * localStorage; a server-backed client can satisfy the same interface later.
 * `save` throws when the data could not be written.
 */
export interface LibraryStore {
  load(): Photo[]
  save(photos: Photo[]): void
}

const STORAGE_KEY = 'openphotos.library'
const seed: Photo[] = []

export const localStorageStore: LibraryStore = {
  load() {
    try {
      return JSON.parse(localStorage.getItem(STORAGE_KEY) || 'null') || seed
    } catch {
      return seed
    }
  },
  save(photos) {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(photos))
  },
}

const isQuota = (e: unknown) =>
  e instanceof DOMException && (e.name === 'QuotaExceededError' || e.code === 22 || e.code === 1014)

/** A plain-language message saying what was not saved, or null when the save worked. */
export function trySave(store: LibraryStore, photos: Photo[]): string | null {
  try {
    store.save(photos)
    return null
  } catch (e) {
    return i18n.t('storage.notSaved', {
      count: photos.length,
      reason: isQuota(e) ? 'quota' : 'refused',
    })
  }
}

export function useLibrary(store: LibraryStore = localStorageStore) {
  const [photos, setPhotos] = useState<Photo[]>(() => store.load())
  const [saveError, setSaveError] = useState<string | null>(null)

  useEffect(() => {
    setSaveError(trySave(store, photos))
  }, [store, photos])

  // A batch is inserted once, keeping the order it was selected in.
  const addPhotos = useCallback((batch: Photo[]) => {
    setPhotos((current) => [...batch, ...current])
  }, [])

  const toggleFavorite = useCallback((id: string) => {
    setPhotos((items) =>
      items.map((p) => (p.id === id ? { ...p, favorite: !p.favorite } : p)),
    )
  }, [])

  const removePhotos = useCallback((ids: string[]) => {
    setPhotos((items) => items.filter((p) => !ids.includes(p.id)))
  }, [])

  return { photos, saveError, addPhotos, toggleFavorite, removePhotos }
}
