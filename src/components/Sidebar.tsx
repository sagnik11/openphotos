import { Link, NavLink } from 'react-router'
import { useQuerySearch } from '../hooks/useQuerySearch'
import { navItems } from '../nav'
import type { Photo } from '../types'
import { Icon } from './Icon'

type Props = { photos: Photo[] }

export function Sidebar({ photos }: Props) {
  const search = useQuerySearch()
  return (
    <aside className="sidebar">
      <Link className="brand" to="/">
        <span className="brand-mark">
          <i />
          <i />
          <i />
        </span>
        OpenPhotos
      </Link>
      <nav aria-label="Library">
        {navItems.map(({ to, icon, label, end }) => (
          <NavLink
            key={to}
            to={{ pathname: to, search }}
            end={end}
            className={({ isActive }) => (isActive ? 'nav-item active' : 'nav-item')}
          >
            <Icon name={icon} />
            <span>{label}</span>
            {to === '/favorites' && <b>{photos.filter((p) => p.favorite).length}</b>}
          </NavLink>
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
