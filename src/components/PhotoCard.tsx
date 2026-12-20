import type { CSSProperties } from 'react'
import type { Photo } from '../types'
import { Icon } from './Icon'

type Props = {
  photo: Photo
  index: number
  selected: boolean
  onOpen: (photo: Photo) => void
  onToggleSelect: (id: string) => void
  onToggleFavorite: (id: string) => void
}

export function PhotoCard({
  photo,
  index,
  selected,
  onOpen,
  onToggleSelect,
  onToggleFavorite,
}: Props) {
  return (
    <article
      className={selected ? 'photo-card selected' : 'photo-card'}
      style={{ '--delay': `${Math.min(index, 8) * 35}ms` } as CSSProperties}
    >
      <button
        className="photo-open"
        onClick={() => onOpen(photo)}
        aria-label={`Open ${photo.name}`}
      >
        <img
          src={photo.url}
          alt={photo.name}
          loading={index > 7 ? 'lazy' : 'eager'}
        />
      </button>
      <button
        className="select-btn"
        aria-label={`Select ${photo.name}`}
        onClick={() => onToggleSelect(photo.id)}
      >
        {selected && <Icon name="check" />}
      </button>
      <button
        className={photo.favorite ? 'favorite-btn favored' : 'favorite-btn'}
        aria-label={photo.favorite ? 'Remove from favorites' : 'Add to favorites'}
        onClick={() => onToggleFavorite(photo.id)}
      >
        <Icon name="heart" />
      </button>
      <div className="photo-meta">
        <b>{photo.name}</b>
        <span>{photo.album}</span>
      </div>
    </article>
  )
}
