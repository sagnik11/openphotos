import { screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { cards, installFakeIdsAndReader, names, photo, seedLibrary, setup } from './test/helpers'
import { history, navLink, renderApp, where } from './test/renderApp'

installFakeIdsAndReader()

const lib = () =>
  seedLibrary([
    photo({ id: 'a', name: 'One', album: 'Summer', favorite: true }),
    photo({ id: 'b', name: 'Two', album: 'Summer' }),
    photo({ id: 'c', name: 'Three', album: 'My Trip' }),
  ])
const h1 = () => screen.getByRole('heading', { level: 1 })

describe('deep links', () => {
  it.each([
    ['/', 'Photos', ['One', 'Two', 'Three']],
    ['/favorites', 'Favorites', ['One']],
    ['/albums', 'Albums', []],
    ['/albums/Summer', 'Summer', ['One', 'Two']],
    ['/albums/My%20Trip', 'My Trip', ['Three']],
  ])('%s renders %s', (path, heading, expected) => {
    lib()
    renderApp(path)
    expect(h1()).toHaveTextContent(heading)
    expect(names()).toEqual(expected)
  })

  it('/photos redirects to / and keeps the search', () => {
    lib()
    renderApp('/photos?q=two')
    expect(where()).toMatchObject({ pathname: '/', search: '?q=two' })
    expect(names()).toEqual(['Two'])
  })

  it('?open=<id> opens the viewer over the route', () => {
    lib()
    renderApp('/favorites?open=a')
    expect(screen.getByRole('dialog', { name: 'One' })).toBeInTheDocument()
    expect(h1()).toHaveTextContent('Favorites')
  })

  it('ignores an unknown ?open id', () => {
    lib()
    renderApp('/?open=nope')
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(cards()).toHaveLength(3)
  })

  it('?q= filters the list and fills the search box', () => {
    lib()
    renderApp('/?q=three')
    expect(names()).toEqual(['Three'])
    expect(screen.getByRole('textbox', { name: /Search photos/ })).toHaveValue('three')
  })
})

describe('navigation', () => {
  it('sidebar links are real links with aria-current on the current page', async () => {
    const user = setup()
    lib()
    renderApp()
    expect(navLink(/^Photos/)).toHaveAttribute('href', '/')
    expect(navLink(/^Photos/)).toHaveAttribute('aria-current', 'page')
    expect(navLink(/^Favorites/)).not.toHaveAttribute('aria-current')
    await user.click(navLink(/^Favorites/))
    expect(where().pathname).toBe('/favorites')
    expect(navLink(/^Favorites/)).toHaveAttribute('aria-current', 'page')
    expect(navLink(/^Photos/)).not.toHaveAttribute('aria-current')
  })

  it('back and forward move between views', async () => {
    const user = setup()
    lib()
    renderApp()
    await user.click(navLink(/^Albums/))
    await user.click(screen.getByRole('link', { name: /Summer/ }))
    expect(where().pathname).toBe('/albums/Summer')
    await history.back()
    expect(h1()).toHaveTextContent('Albums')
    await history.back()
    expect(h1()).toHaveTextContent('Photos')
    await history.forward()
    expect(h1()).toHaveTextContent('Albums')
  })

  it('keeps the search when switching views', async () => {
    const user = setup()
    lib()
    renderApp('/?q=o')
    await user.click(navLink(/^Favorites/))
    expect(where()).toMatchObject({ pathname: '/favorites', search: '?q=o' })
  })

  it('album names with spaces round-trip through the URL', async () => {
    const user = setup()
    lib()
    renderApp('/albums')
    await user.click(screen.getByRole('link', { name: /My Trip/ }))
    expect(where().pathname).toBe('/albums/My%20Trip')
    expect(names()).toEqual(['Three'])
  })
})

describe('viewer and history', () => {
  it('opening pushes ?open=<id>; back closes and forward reopens', async () => {
    const user = setup()
    lib()
    renderApp()
    await user.click(screen.getByRole('button', { name: 'Open Two' }))
    expect(where().search).toBe('?open=b')
    expect(screen.getByRole('dialog', { name: 'Two' })).toBeInTheDocument()

    await history.back()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(where().search).toBe('')
    await history.forward()
    expect(screen.getByRole('dialog', { name: 'Two' })).toBeInTheDocument()
  })

  it('stepping replaces the entry, so one Back closes the viewer', async () => {
    const user = setup()
    lib()
    renderApp()
    await user.click(screen.getByRole('button', { name: 'Open One' }))
    await user.keyboard('{ArrowRight}{ArrowRight}')
    expect(where().search).toBe('?open=c')
    expect(screen.getByRole('dialog', { name: 'Three' })).toBeInTheDocument()
    await history.back()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(where().pathname).toBe('/')
  })

  it('Esc closes the viewer and removes ?open from the URL', async () => {
    const user = setup()
    lib()
    renderApp()
    await user.click(screen.getByRole('button', { name: 'Open One' }))
    await user.keyboard('{Escape}')
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(where().search).toBe('')
  })

  it('closing a viewer that a deep link opened replaces the entry', async () => {
    const user = setup()
    lib()
    renderApp('/?open=a')
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Close photo' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(where()).toMatchObject({ pathname: '/', search: '' })
  })
})

describe('not found', () => {
  it('shows a 404 page with a link home', async () => {
    const user = setup()
    lib()
    renderApp('/nope/at/all')
    expect(h1()).toHaveTextContent('Page not found')
    expect(cards()).toHaveLength(0)
    await user.click(screen.getByRole('link', { name: 'Go to Photos' }))
    expect(where().pathname).toBe('/')
    expect(names()).toEqual(['One', 'Two', 'Three'])
  })

  it('a path under a known route is also unknown', () => {
    renderApp('/favorites/extra')
    expect(h1()).toHaveTextContent('Page not found')
  })
})

describe('small-screen tab bar', () => {
  const tabs = () => within(screen.getByRole('navigation', { name: 'Library tabs' }))

  it('has Photos, Favorites and Albums links', () => {
    renderApp()
    expect(tabs().getAllByRole('link').map((a) => a.textContent)).toEqual(['Photos', 'Favorites', 'Albums'])
  })

  it('marks the current tab with aria-current and follows navigation', async () => {
    const user = setup()
    renderApp()
    expect(tabs().getByRole('link', { name: 'Photos' })).toHaveAttribute('aria-current', 'page')
    await user.click(tabs().getByRole('link', { name: 'Albums' }))
    expect(where().pathname).toBe('/albums')
    expect(tabs().getByRole('link', { name: 'Albums' })).toHaveAttribute('aria-current', 'page')
    expect(tabs().getByRole('link', { name: 'Photos' })).not.toHaveAttribute('aria-current')
  })

  it('keeps Albums current inside an album', () => {
    lib()
    renderApp('/albums/Summer')
    expect(tabs().getByRole('link', { name: 'Albums' })).toHaveAttribute('aria-current', 'page')
  })
})
