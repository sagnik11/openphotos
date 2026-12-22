import { useEffect, useMemo } from 'react'
import type { LibraryStore } from '../store/types'
import type { Photo } from '../types'
import type { UploadSnapshot } from './engine'

/** After the upload: the server is making previews, they are there, or none could be made. */
export type Processing = 'processing' | 'ready' | 'failed'

/** A finished file whose row has not come with the change feed by then is asked for by id. */
export const ROW_WAIT_MS = 3_000

function stageOf(photo: Photo): Processing | null {
  const media = photo.server
  if (!media) return null
  if (media.status === 'pending' || media.videoStatus === 'pending') return 'processing'
  return media.status === 'ready' ? 'ready' : 'failed'
}

/**
 * What the server is still doing with the files that were just uploaded, by asset id. A file with no entry is stored,
 * and the server has not said more about it yet. `version` is the store's: the rows change with it.
 */
export function useProcessing(store: LibraryStore, version: number, snapshot: UploadSnapshot): ReadonlyMap<string, Processing> {
  const ids = useMemo(() => snapshot.items.flatMap((i) => (i.state === 'done' && i.assetId ? [i.assetId] : [])).join(' '), [snapshot.items])

  useEffect(() => {
    if (!ids) return
    const timer = setTimeout(() => {
      const unknown = ids.split(' ').filter((id) => store.photoState(id) === 'unknown')
      if (unknown.length > 0) void store.loadPhotos(unknown)
    }, ROW_WAIT_MS)
    return () => clearTimeout(timer)
  }, [store, ids])

  return useMemo(() => {
    const stages = new Map<string, Processing>()
    if (version < 0 || !ids) return stages
    for (const id of ids.split(' ')) {
      const photo = store.photo(id)
      const stage = photo && stageOf(photo)
      if (stage) stages.set(id, stage)
    }
    return stages
  }, [store, version, ids])
}
