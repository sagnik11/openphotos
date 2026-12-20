import { act, render, screen, within } from '@testing-library/react'
import { MemoryRouter, useLocation, useNavigate } from 'react-router'
import App from '../App'

let current = { pathname: '/', search: '' }
let navigate: ReturnType<typeof useNavigate> = () => {}
// oxlint-disable-next-line react-refresh/only-export-components
function Spy() {
  current = useLocation()
  navigate = useNavigate()
  return null
}

type Entry = string | { pathname: string; search?: string }

/** Renders the whole app at `route` (or a history stack), as the browser would after loading that URL. */
export function renderApp(route: Entry | Entry[] = '/') {
  const entries = Array.isArray(route) ? route : [route]
  return render(
    <MemoryRouter initialEntries={entries} initialIndex={entries.length - 1}>
      <Spy />
      <App />
    </MemoryRouter>,
  )
}

/** The current router location (pathname and search). */
export const where = () => current

/** The browser's back and forward buttons. */
export const history = {
  back: () => act(() => void navigate(-1)),
  forward: () => act(() => void navigate(1)),
}

/** A link in the sidebar navigation (the tab bar has the same links, so scope to one). */
export const navLink = (name: string | RegExp) =>
  within(screen.getByRole('navigation', { name: 'Library' })).getByRole('link', { name })
