import { useCallback, useEffect, useState } from 'react'
import type { Photo } from '../types'

/**
 * Persistence boundary for the photo library. The only implementation today is
 * localStorage; a server-backed client can satisfy the same interface later.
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

export function useLibrary(store: LibraryStore = localStorageStore) {
  const [photos, setPhotos] = useState<Photo[]>(() => store.load())

  useEffect(() => {
    store.save(photos)
  }, [store, photos])

  const addPhoto = useCallback((photo: Photo) => {
    setPhotos((current) => [photo, ...current])
  }, [])

  const toggleFavorite = useCallback((id: string) => {
    setPhotos((items) =>
      items.map((p) => (p.id === id ? { ...p, favorite: !p.favorite } : p)),
    )
  }, [])

  const removePhotos = useCallback((ids: string[]) => {
    setPhotos((items) => items.filter((p) => !ids.includes(p.id)))
  }, [])

  return { photos, addPhoto, toggleFavorite, removePhotos }
}
