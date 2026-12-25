import { Fragment, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Link, NavLink } from 'react-router'
import { useAuth } from '../auth/session'
import { endPhotoDrag, photoDrag, type PhotoDrag } from '../dnd/photoDrag'
import { useMapSearch, useQuerySearch } from '../hooks/useQuerySearch'
import { usePeopleShown } from '../ml/state'
import { navItems } from '../nav'
import { useUsage } from '../storage/useUsage'
import { formatBytes } from '../upload/format'
import { cx } from '../ui/cx'
import { Icon } from './Icon'

type Props = {
  /** Null until they are known. */
  counts: { photos: number; favorites: number } | null
  mode: 'local' | 'server'
  /** Shows "Shared with me" (a server library). */
  shared?: boolean
  /** The albums photos can be added to (a server library), listed under Albums as drop targets. */
  albums?: Array<{ id: string; name: string; to: string }>
  onDropPhotos?: (albumId: string, drag: PhotoDrag) => void
}

export function Sidebar({ counts, mode, shared = false, albums = [], onDropPhotos }: Props) {
  const [over, setOver] = useState<string | null>(null)
  const search = useQuerySearch()
  const mapSearch = useMapSearch()
  const { t } = useTranslation()
  const { state } = useAuth()
  const people = usePeopleShown()
  const usage = useUsage({ late: true })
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
          <Fragment key={to}>
            <NavLink to={{ pathname: to, search }} end={end} className={({ isActive }) => (isActive ? 'nav-item active' : 'nav-item')}>
              <Icon name={icon} />
              <span>{t(`nav.${id}`)}</span>
              {to === '/favorites' && counts && <b>{counts.favorites}</b>}
            </NavLink>
            {id === 'albums' && albums.length > 0 && (
              <ul className="sidebar-albums" aria-label={t('albums.sidebar')}>
                {albums.map((album) => (
                  <li key={album.id}>
                    <NavLink
                      to={{ pathname: album.to, search }}
                      draggable={false}
                      className={({ isActive }) => cx('nav-item', isActive && 'active', over === album.id && 'is-drop')}
                      onDragOver={(e) => {
                        if (!photoDrag(e.dataTransfer)) return
                        e.preventDefault()
                        e.dataTransfer.dropEffect = 'copy'
                        setOver(album.id)
                      }}
                      onDragLeave={() => setOver((now) => (now === album.id ? null : now))}
                      onDrop={(e) => {
                        const drag = photoDrag(e.dataTransfer)
                        setOver(null)
                        if (!drag) return
                        e.preventDefault()
                        endPhotoDrag()
                        onDropPhotos?.(album.id, drag)
                      }}
                    >
                      <span>{album.name}</span>
                    </NavLink>
                  </li>
                ))}
              </ul>
            )}
          </Fragment>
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
        {mode === 'server' && people && (
          <NavLink to="/people" className={({ isActive }) => (isActive ? 'nav-item active' : 'nav-item')}>
            <Icon name="people" />
            <span>{t('nav.people')}</span>
          </NavLink>
        )}
        {mode === 'server' && (
          <NavLink to="/tags" className={({ isActive }) => (isActive ? 'nav-item active' : 'nav-item')}>
            <Icon name="tag" />
            <span>{t('nav.tags')}</span>
          </NavLink>
        )}
        {shared && (
          <NavLink to={{ pathname: '/shared', search }} className={({ isActive }) => (isActive ? 'nav-item active' : 'nav-item')}>
            <Icon name="shared" />
            <span>{t('nav.shared')}</span>
          </NavLink>
        )}
        {mode === 'server' && (
          <NavLink to="/duplicates" className={({ isActive }) => (isActive ? 'nav-item active' : 'nav-item')}>
            <Icon name="similar" />
            <span>{t('nav.duplicates')}</span>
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
          {counts && <small>{t('sidebar.serverCount', { count: counts.photos })}</small>}
          {usage.usage && <small>{t('sidebar.used', { bytes: formatBytes(usage.usage.library.totalBytes) })}</small>}
        </div>
      ) : (
        <div className="storage-note">
          <span>{t('sidebar.storedOnDevice')}</span>
          <div>
            <i style={{ width: `${Math.min(100, (counts?.photos ?? 0) * 4)}%` }} />
          </div>
          <small>{t('sidebar.localCount', { count: counts?.photos ?? 0 })}</small>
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
