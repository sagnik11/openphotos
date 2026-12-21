import { useTranslation } from 'react-i18next'
import { NavLink } from 'react-router'
import { useAuth } from '../auth/session'
import { useQuerySearch } from '../hooks/useQuerySearch'
import { navItems } from '../nav'
import { Icon } from './Icon'

/** Bottom navigation below 60rem, where the sidebar is hidden. */
export function TabBar() {
  const search = useQuerySearch()
  const { t } = useTranslation()
  const { state } = useAuth()
  const signedIn = state.status === 'signed-in'
  return (
    <nav className={signedIn ? 'tab-bar tab-bar--4' : 'tab-bar'} aria-label={t('landmark.tabs')}>
      {navItems.map(({ to, icon, id, end }) => (
        <NavLink key={to} to={{ pathname: to, search }} end={end}>
          <Icon name={icon} />
          <span>{t(`nav.${id}`)}</span>
        </NavLink>
      ))}
      {signedIn && (
        <NavLink to="/account">
          <Icon name="user" />
          <span>{t('nav.account')}</span>
        </NavLink>
      )}
    </nav>
  )
}
