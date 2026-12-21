import { useTranslation } from 'react-i18next'
import { Link, NavLink } from 'react-router'
import { useAuth } from '../auth/session'
import { useQuerySearch } from '../hooks/useQuerySearch'
import { navItems } from '../nav'
import { Icon } from './Icon'

type Props = { counts: { photos: number; favorites: number }; mode: 'local' | 'server' }

export function Sidebar({ counts, mode }: Props) {
  const search = useQuerySearch()
  const { t } = useTranslation()
  const { state } = useAuth()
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
