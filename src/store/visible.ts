import type { Photo, View } from '../types'

/** The photos the grid (and the viewer's prev/next) should show. */
export function visiblePhotos(photos: Photo[], view: View, album: string | null, query: string) {
  const q = query.toLowerCase()
  return photos.filter(
    (p) =>
      (view === 'photos' || (view === 'favorites' && p.favorite) || (view === 'albums' && p.album === album)) &&
      `${p.name} ${p.album}`.toLowerCase().includes(q),
  )
}
