import type { Photo } from '../types'

type Props = {
  albums: string[]
  photos: Photo[]
  onOpenAlbum: (album: string) => void
}

export function AlbumRow({ albums, photos, onOpenAlbum }: Props) {
  return (
    <div className="album-row">
      {albums.map((album) => (
        <button key={album} onClick={() => onOpenAlbum(album)}>
          <span>{photos.filter((p) => p.album === album).length}</span>
          <b>{album}</b>
        </button>
      ))}
    </div>
  )
}
