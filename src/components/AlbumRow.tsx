import { Link } from 'react-router'
import { useQuerySearch } from '../hooks/useQuerySearch'
import type { AlbumSummary } from '../types'

type Props = { albums: AlbumSummary[] }

export function AlbumRow({ albums }: Props) {
  const search = useQuerySearch()
  return (
    <div className="album-row">
      {albums.map((album) => (
        <Link
          key={album.id}
          to={{ pathname: `/albums/${encodeURIComponent(album.id)}`, search }}
          className={album.coverUrl ? 'has-cover' : undefined}
          style={album.coverUrl ? { backgroundImage: `url("${album.coverUrl}")` } : undefined}
        >
          <span>{album.count}</span>
          <b>{album.name}</b>
        </Link>
      ))}
    </div>
  )
}
