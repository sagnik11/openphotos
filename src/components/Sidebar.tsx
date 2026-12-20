import type { Photo, View } from '../types'
import { Icon } from './Icon'

const items = [
  ['photos', 'photos', 'Photos'],
  ['favorites', 'heart', 'Favorites'],
  ['albums', 'album', 'Albums'],
] as const

type Props = {
  view: View
  photos: Photo[]
  onSelectView: (view: View) => void
}

export function Sidebar({ view, photos, onSelectView }: Props) {
  return (
    <aside className="sidebar">
      <a className="brand" href="#top">
        <span className="brand-mark">
          <i />
          <i />
          <i />
        </span>
        OpenPhotos
      </a>
      <nav aria-label="Library">
        {items.map(([key, icon, label]) => (
          <button
            key={key}
            className={view === key ? 'nav-item active' : 'nav-item'}
            onClick={() => onSelectView(key)}
          >
            <Icon name={icon} />
            <span>{label}</span>
            {key === 'favorites' && <b>{photos.filter((p) => p.favorite).length}</b>}
          </button>
        ))}
      </nav>
      <div className="storage-note">
        <span>Stored on this device</span>
        <div>
          <i style={{ width: `${Math.min(100, photos.length * 4)}%` }} />
        </div>
        <small>{photos.length} photos in your local library</small>
      </div>
      <a
        className="github-link"
        href="https://github.com/sagnik11/openphotos"
        target="_blank"
        rel="noreferrer"
      >
        Open source ↗
      </a>
    </aside>
  )
}
