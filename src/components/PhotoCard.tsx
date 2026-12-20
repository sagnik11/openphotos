import type { CSSProperties } from 'react'
import { useTranslation } from 'react-i18next'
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
  const { t } = useTranslation()
  return (
    <article
      className={selected ? 'photo-card selected' : 'photo-card'}
      style={{ '--delay': `${Math.min(index, 8) * 35}ms` } as CSSProperties}
    >
      <button
        className="photo-open"
        onClick={() => onOpen(photo)}
        aria-label={t('photo.open', { name: photo.name })}
      >
        <img
          src={photo.url}
          alt={photo.name}
          loading={index > 7 ? 'lazy' : 'eager'}
        />
      </button>
      <button
        className="select-btn"
        aria-label={t('photo.select', { name: photo.name })}
        onClick={() => onToggleSelect(photo.id)}
      >
        {selected && <Icon name="check" />}
      </button>
      <button
        className={photo.favorite ? 'favorite-btn favored' : 'favorite-btn'}
        aria-label={photo.favorite ? t('photo.removeFavorite') : t('photo.addFavorite')}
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
