import type { Photo } from '../types'
import { Icon } from './Icon'

type Props = {
  photo: Photo
  onClose: () => void
  onFavorite: (id: string) => void
  onShare: (photo: Photo) => void
  onRemove: (ids: string[]) => void
}

const formatDate = (time: number) =>
  new Intl.DateTimeFormat(undefined, { dateStyle: 'medium' }).format(time)

export function Viewer({ photo, onClose, onFavorite, onShare, onRemove }: Props) {
  return (
    <dialog
      open
      className="lightbox"
      aria-label={photo.name}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose()
      }}
    >
      <div className="lightbox-card">
        <img src={photo.url} alt={photo.name} />
        <div className="lightbox-info">
          <div>
            <h2>{photo.name}</h2>
            <p>
              {photo.album} · {formatDate(photo.createdAt)}
            </p>
          </div>
          <div className="lightbox-actions">
            <button onClick={() => onFavorite(photo.id)}>
              <Icon name="heart" />
              {photo.favorite ? 'Favorited' : 'Favorite'}
            </button>
            <button onClick={() => onShare(photo)}>
              <Icon name="share" />
              Share
            </button>
            <button onClick={() => onRemove([photo.id])}>
              <Icon name="trash" />
              Remove
            </button>
            <button aria-label="Close photo" onClick={onClose}>
              <Icon name="close" />
            </button>
          </div>
        </div>
      </div>
    </dialog>
  )
}
