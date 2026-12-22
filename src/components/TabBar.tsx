import { useTranslation } from 'react-i18next'
import { NavLink } from 'react-router'
import { useAuth } from '../auth/session'
import { useMapSearch, useQuerySearch } from '../hooks/useQuerySearch'
import { navItems } from '../nav'
import { Icon } from './Icon'

/** Bottom navigation below 60rem, where the sidebar is hidden. `shared` adds "Shared", `map` adds "Map" (a server library). */
export function TabBar({ shared = false, map = false }: { shared?: boolean; map?: boolean }) {
  const search = useQuerySearch()
  const mapSearch = useMapSearch()
  const { t } = useTranslation()
  const { state } = useAuth()
  const signedIn = state.status === 'signed-in'
  const tabs = navItems.length + (signedIn ? 1 : 0) + (shared ? 1 : 0) + (map ? 1 : 0)
  return (
    <nav className="tab-bar" style={{ gridTemplateColumns: `repeat(${tabs}, 1fr)` }} aria-label={t('landmark.tabs')}>
      {navItems.map(({ to, icon, id, end }) => (
        <NavLink key={to} to={{ pathname: to, search }} end={end}>
          <Icon name={icon} />
          <span>{t(`nav.${id}`)}</span>
        </NavLink>
      ))}
      {map && (
        <NavLink to={{ pathname: '/map', search: mapSearch }}>
          <Icon name="map" />
          <span>{t('nav.map')}</span>
        </NavLink>
      )}
      {shared && (
        <NavLink to={{ pathname: '/shared', search }}>
          <Icon name="shared" />
          <span>{t('nav.sharedShort')}</span>
        </NavLink>
      )}
      {signedIn && (
        <NavLink to="/account">
          <Icon name="user" />
          <span>{t('nav.account')}</span>
        </NavLink>
      )}
    </nav>
  )
}
