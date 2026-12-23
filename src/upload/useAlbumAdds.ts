import { browserStorage } from '../browserStorage'
import { useEffect, useState } from 'react'
import { isApiError } from '../api/http'
import { createLibraryApi } from '../store/api'
import type { LibraryStore } from '../store/types'
import { AlbumAdds, type AlbumAddDrop } from './albumAdds'
import type { UploadEngine } from './engine'

/**
 * Connects the upload engine to the album-add queue for the signed-in user: every file of an album upload that
 * finishes is queued for its album. Lives in the app shell, so it keeps working whichever page is open.
 */
export function useAlbumAdds(
  engine: UploadEngine | null,
  store: LibraryStore,
  userId: string | null,
  onDropped: (albumId: string, reason: AlbumAddDrop, count: number) => void,
): AlbumAdds | null {
  const [adds, setAdds] = useState<AlbumAdds | null>(null)
  const [dropped] = useState(() => ({ current: onDropped }))
  useEffect(() => {
    dropped.current = onDropped
  })

  useEffect(() => {
    if (!engine || !userId || store.mode !== 'server') return
    const api = createLibraryApi()
    const queue = new AlbumAdds({
      userId,
      storage: browserStorage(),
      send: (albumId, ids) => api.addToAlbum(albumId, ids),
      albumExists: (albumId) =>
        api.album(albumId).then(
          () => true,
          (error: unknown) => {
            if (isApiError(error) && error.status === 404) return false
            throw error
          },
        ),
      onAdded: (albumId) => store.albumAdded(albumId),
      onDropped: (albumId, reason, count) => dropped.current(albumId, reason, count),
    })
    const off = engine.onFinished((finished) => {
      if (finished.albumId) queue.enqueue(finished.albumId, finished.assetId)
    })
    setAdds(queue)
    return () => {
      off()
      queue.dispose()
      setAdds(null)
    }
  }, [engine, store, userId, dropped])

  return adds
}
