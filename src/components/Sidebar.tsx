import { useTranslation } from 'react-i18next'
import { Link, NavLink } from 'react-router'
import { useQuerySearch } from '../hooks/useQuerySearch'
import { navItems } from '../nav'
import type { Photo } from '../types'
import { Icon } from './Icon'

type Props = { photos: Photo[] }

export function Sidebar({ photos }: Props) {
  const search = useQuerySearch()
  const { t } = useTranslation()
  return (
    <aside className="sidebar">
      <Link className="brand" to="/">
        <span className="brand-mark">
          <i />
          <i />
          <i />
        </span>
        {t('app.name')}
      </Link>
      <nav aria-label={t('landmark.library')}>
        {navItems.map(({ to, icon, id, end }) => (
          <NavLink
            key={to}
            to={{ pathname: to, search }}
            end={end}
            className={({ isActive }) => (isActive ? 'nav-item active' : 'nav-item')}
          >
            <Icon name={icon} />
            <span>{t(`nav.${id}`)}</span>
            {to === '/favorites' && <b>{photos.filter((p) => p.favorite).length}</b>}
          </NavLink>
        ))}
      </nav>
      <div className="storage-note">
        <span>{t('sidebar.storedOnDevice')}</span>
        <div>
          <i style={{ width: `${Math.min(100, photos.length * 4)}%` }} />
        </div>
        <small>{t('sidebar.localCount', { count: photos.length })}</small>
      </div>
      <a
        className="github-link"
        href="https://github.com/sagnik11/openphotos"
        target="_blank"
        rel="noreferrer"
      >
        {t('sidebar.openSource')}
      </a>
    </aside>
  )
}
