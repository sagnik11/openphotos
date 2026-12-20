import { NavLink } from 'react-router'
import { useQuerySearch } from '../hooks/useQuerySearch'
import { navItems } from '../nav'
import { Icon } from './Icon'

/** Bottom navigation below 60rem, where the sidebar is hidden. */
export function TabBar() {
  const search = useQuerySearch()
  return (
    <nav className="tab-bar" aria-label="Library tabs">
      {navItems.map(({ to, icon, label, end }) => (
        <NavLink key={to} to={{ pathname: to, search }} end={end}>
          <Icon name={icon} />
          <span>{label}</span>
        </NavLink>
      ))}
    </nav>
  )
}
