import { useCallback } from 'react'
import type { Photo } from '../types'
import { readFiles, summarize } from './addFiles'

/** Reads the chosen files, inserts them once in selection order and reports the outcome. */
export function useImport(addPhotos: (photos: Photo[]) => void, notify: (message: string) => void) {
  return useCallback(
    async (files: File[]) => {
      if (!files.length) return
      const result = await readFiles(files)
      if (result.photos.length) addPhotos(result.photos)
      notify(summarize(result))
    },
    [addPhotos, notify],
  )
}
