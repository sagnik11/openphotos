import { screen } from '@testing-library/react'
import { beforeEach, describe, expect, it } from 'vitest'
import { photo, seedLibrary, cards, names, setup, installFakeIdsAndReader } from './test/helpers'
import { navLink, renderApp } from './test/renderApp'

installFakeIdsAndReader()

describe('favorites', () => {
  beforeEach(() => seedLibrary([photo({ id: 'a', name: 'Alpha' }), photo({ id: 'b', name: 'Beta', favorite: true })]))

  it('toggles the favorite button label and the Favorites count', async () => {
    const user = setup()
    renderApp()
    const nav = navLink(/^Favorites/)
    expect(nav).toHaveTextContent('1')

    await user.click(screen.getByRole('button', { name: 'Add to favorites' }))
    expect(nav).toHaveTextContent('2')
    expect(screen.queryByRole('button', { name: 'Add to favorites' })).not.toBeInTheDocument()

    const off = screen.getAllByRole('button', { name: 'Remove from favorites' })
    expect(off).toHaveLength(2)
    await user.click(off[0])
    expect(nav).toHaveTextContent('1')
  })

  it('the Favorites view lists only favorites', async () => {
    const user = setup()
    renderApp()
    await user.click(navLink(/^Favorites/))
    expect(screen.getByRole('heading', { level: 1, name: 'Favorites' })).toBeInTheDocument()
    expect(names()).toEqual(['Beta'])
    expect(screen.getByText('1 photo')).toBeInTheDocument()
  })

  it('unfavoriting inside the Favorites view removes the card from view', async () => {
    const user = setup()
    renderApp()
    await user.click(navLink(/^Favorites/))
    await user.click(screen.getByRole('button', { name: 'Remove from favorites' }))
    expect(cards()).toHaveLength(0)
    expect(screen.getByRole('heading', { name: 'Your library is quiet' })).toBeInTheDocument()
  })
})

describe('select and remove', () => {
  beforeEach(() => seedLibrary([photo({ id: 'a', name: 'Alpha' }), photo({ id: 'b', name: 'Beta' }), photo({ id: 'c', name: 'Gamma' })]))

  it('shows a selection bar with the count and removes the selected photos', async () => {
    const user = setup()
    renderApp()
    expect(screen.queryByText(/selected/)).not.toBeInTheDocument()

    await user.click(screen.getByRole('checkbox', { name: 'Select Alpha' }))
    await user.click(screen.getByRole('checkbox', { name: 'Select Gamma' }))
    expect(screen.getByText('2 selected')).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Remove' }))
    expect(names()).toEqual(['Beta'])
    expect(screen.queryByText(/selected/)).not.toBeInTheDocument()
    expect(screen.getByText('Moved out of your library')).toBeInTheDocument()
  })

  it('selecting a selected photo again deselects it', async () => {
    const user = setup()
    renderApp()
    await user.click(screen.getByRole('checkbox', { name: 'Select Alpha' }))
    await user.click(screen.getByRole('checkbox', { name: 'Select Alpha' }))
    expect(screen.queryByText(/selected/)).not.toBeInTheDocument()
  })

  it('Clear selection keeps the photos', async () => {
    const user = setup()
    renderApp()
    await user.click(screen.getByRole('checkbox', { name: 'Select Beta' }))
    await user.click(screen.getByRole('button', { name: 'Clear selection' }))
    expect(screen.queryByText(/selected/)).not.toBeInTheDocument()
    expect(cards()).toHaveLength(3)
  })

  it('switching views clears the selection', async () => {
    const user = setup()
    renderApp()
    await user.click(screen.getByRole('checkbox', { name: 'Select Beta' }))
    await user.click(navLink(/^Albums/))
    expect(screen.queryByText(/selected/)).not.toBeInTheDocument()
  })
})

describe('search', () => {
  beforeEach(() =>
    seedLibrary([
      photo({ id: 'a', name: 'Beach Day', album: 'Summer' }),
      photo({ id: 'b', name: 'Mountain', album: 'Hikes' }),
      photo({ id: 'c', name: 'Dog', album: 'Imports' }),
    ]),
  )

  it('filters by name, case-insensitively', async () => {
    const user = setup()
    renderApp()
    await user.type(screen.getByRole('textbox', { name: /Search photos/ }), 'BEACH')
    expect(names()).toEqual(['Beach Day'])
    expect(screen.getByText('1 photo')).toBeInTheDocument()
  })

  it('filters by album name', async () => {
    const user = setup()
    renderApp()
    await user.type(screen.getByRole('textbox', { name: /Search photos/ }), 'hikes')
    expect(names()).toEqual(['Mountain'])
  })

  it('shows a Nothing found empty state and Clear search restores the list', async () => {
    const user = setup()
    renderApp()
    await user.type(screen.getByRole('textbox', { name: /Search photos/ }), 'zzz')
    expect(screen.getByRole('heading', { name: 'Nothing found' })).toBeInTheDocument()
    expect(screen.getByText(/No photos match/)).toHaveTextContent('zzz')
    expect(screen.getByText('0 photos')).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Clear search' }))
    expect(cards()).toHaveLength(3)
    expect(screen.getByRole('textbox', { name: /Search photos/ })).toHaveValue('')
  })

  it('search combines with the Favorites view', async () => {
    const user = setup()
    seedLibrary([photo({ id: 'a', name: 'Beach Day', favorite: true }), photo({ id: 'b', name: 'Beach Two' }), photo({ id: 'c', name: 'Dog', favorite: true })])
    renderApp()
    await user.click(navLink(/^Favorites/))
    await user.type(screen.getByRole('textbox', { name: /Search photos/ }), 'beach')
    expect(names()).toEqual(['Beach Day'])
  })
})
