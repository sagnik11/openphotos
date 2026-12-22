import { useTranslation } from 'react-i18next'
import { Link, NavLink } from 'react-router'
import { useAuth } from '../auth/session'
import { useMapSearch, useQuerySearch } from '../hooks/useQuerySearch'
import { navItems } from '../nav'
import { useUsage } from '../storage/useUsage'
import { formatBytes } from '../upload/format'
import { Icon } from './Icon'

type Props = {
  counts: { photos: number; favorites: number }
  mode: 'local' | 'server'
  /** Shows "Shared with me" (a server library). */
  shared?: boolean
}

export function Sidebar({ counts, mode, shared = false }: Props) {
  const search = useQuerySearch()
  const mapSearch = useMapSearch()
  const { t } = useTranslation()
  const { state } = useAuth()
  const usage = useUsage()
  const role = state.status === 'signed-in' ? state.user.role : null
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
            {to === '/favorites' && <b>{counts.favorites}</b>}
          </NavLink>
        ))}
        {mode === 'server' && (
          <NavLink to={{ pathname: '/map', search: mapSearch }} className={({ isActive }) => (isActive ? 'nav-item active' : 'nav-item')}>
            <Icon name="map" />
            <span>{t('nav.map')}</span>
          </NavLink>
        )}
        {mode === 'server' && (
          <NavLink to="/places" className={({ isActive }) => (isActive ? 'nav-item active' : 'nav-item')}>
            <Icon name="place" />
            <span>{t('nav.places')}</span>
          </NavLink>
        )}
        {shared && (
          <NavLink to={{ pathname: '/shared', search }} className={({ isActive }) => (isActive ? 'nav-item active' : 'nav-item')}>
            <Icon name="shared" />
            <span>{t('nav.shared')}</span>
          </NavLink>
        )}
        {mode === 'server' && (
          <NavLink to={{ pathname: '/trash', search }} className={({ isActive }) => (isActive ? 'nav-item active' : 'nav-item')}>
            <Icon name="trash" />
            <span>{t('nav.trash')}</span>
          </NavLink>
        )}
      </nav>
      {role && (
        // Only with a server and a signed-in user; local mode renders exactly as before.
        <nav aria-label={t('landmark.account')} className="account-nav">
          <NavLink to="/account" className={({ isActive }) => (isActive ? 'nav-item active' : 'nav-item')}>
            <Icon name="user" />
            <span>{t('nav.account')}</span>
          </NavLink>
          {(role === 'owner' || role === 'admin') && (
            <NavLink to="/admin/users" className={({ isActive }) => (isActive ? 'nav-item active' : 'nav-item')}>
              <Icon name="users" />
              <span>{t('nav.users')}</span>
            </NavLink>
          )}
          {role === 'owner' && (
            <NavLink to="/admin/storage" className={({ isActive }) => (isActive ? 'nav-item active' : 'nav-item')}>
              <Icon name="bucket" />
              <span>{t('nav.storage')}</span>
            </NavLink>
          )}
        </nav>
      )}
      {mode === 'server' ? (
        <div className="storage-note">
          <span>{t('sidebar.storedOnServer')}</span>
          <small>{t('sidebar.serverCount', { count: counts.photos })}</small>
          {usage.usage && <small>{t('sidebar.used', { bytes: formatBytes(usage.usage.library.totalBytes) })}</small>}
        </div>
      ) : (
        <div className="storage-note">
          <span>{t('sidebar.storedOnDevice')}</span>
          <div>
            <i style={{ width: `${Math.min(100, counts.photos * 4)}%` }} />
          </div>
          <small>{t('sidebar.localCount', { count: counts.photos })}</small>
        </div>
      )}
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
