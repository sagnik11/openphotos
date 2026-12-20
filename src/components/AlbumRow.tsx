import { Link } from 'react-router'
import { useQuerySearch } from '../hooks/useQuerySearch'
import type { Photo } from '../types'

type Props = {
  albums: string[]
  photos: Photo[]
}

export function AlbumRow({ albums, photos }: Props) {
  const search = useQuerySearch()
  return (
    <div className="album-row">
      {albums.map((album) => (
        <Link key={album} to={{ pathname: `/albums/${encodeURIComponent(album)}`, search }}>
          <span>{photos.filter((p) => p.album === album).length}</span>
          <b>{album}</b>
        </Link>
      ))}
    </div>
  )
}
