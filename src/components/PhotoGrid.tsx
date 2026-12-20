import type { Photo } from '../types'
import { PhotoCard } from './PhotoCard'

type Props = {
  photos: Photo[]
  selected: string[]
  onOpen: (photo: Photo) => void
  onToggleSelect: (id: string) => void
  onToggleFavorite: (id: string) => void
}

export function PhotoGrid({ photos, selected, ...handlers }: Props) {
  return (
    <div className="photo-grid">
      {photos.map((photo, index) => (
        <PhotoCard
          key={photo.id}
          photo={photo}
          index={index}
          selected={selected.includes(photo.id)}
          {...handlers}
        />
      ))}
    </div>
  )
}
