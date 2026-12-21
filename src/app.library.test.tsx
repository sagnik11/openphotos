import { screen, within, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { KEY, photo, seedLibrary, stored, file, cards, names, setup, fileInput, installFakeIdsAndReader } from './test/helpers'
import { navLink, renderApp } from './test/renderApp'

installFakeIdsAndReader()

describe('empty library', () => {
  it('shows the empty state, zero counts and nothing in storage until a photo is added', () => {
    renderApp()
    expect(screen.getByRole('heading', { level: 1, name: 'Photos' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Your library is quiet' })).toBeInTheDocument()
    expect(screen.getByText('0 photos')).toBeInTheDocument()
    expect(screen.getByText('0 photos in your local library')).toBeInTheDocument()
    expect(navLink(/^Favorites/)).toHaveTextContent('0')
  })

  it('falls back to an empty library when stored JSON is corrupt', () => {
    localStorage.setItem(KEY, '{not json')
    renderApp()
    expect(screen.getByRole('heading', { name: 'Your library is quiet' })).toBeInTheDocument()
  })

  it('the empty-state button opens the file picker', async () => {
    const user = setup()
    renderApp()
    const click = vi.spyOn(fileInput(), 'click')
    await user.click(within(screen.getByRole('heading', { name: 'Your library is quiet' }).parentElement!).getByRole('button', { name: 'Add photos' }))
    expect(click).toHaveBeenCalledOnce()
  })
})

describe('adding photos', () => {
  it('adds a card per image file, strips the extension and files them under Imports', async () => {
    const user = setup()
    renderApp()
    await user.upload(fileInput(), [file('beach.jpg', 'image/jpeg'), file('trip.final.png', 'image/png')])

    await waitFor(() => expect(cards()).toHaveLength(2))
    // OP-007: a batch is inserted once, in the order it was selected.
    expect(names()).toEqual(['beach', 'trip.final'])
    expect(screen.getAllByText('Imports').length).toBeGreaterThanOrEqual(2)
    expect(screen.getByRole('img', { name: 'beach' })).toHaveAttribute('src', 'data:image/jpeg;base64,beach.jpg')
    expect(screen.getByText('2 photos')).toBeInTheDocument()
    expect(screen.getByText('2 photos added')).toBeInTheDocument()
  })

  it('skips non-image files and reports them in the toast', async () => {
    const user = setup()
    renderApp()
    await user.upload(fileInput(), [file('notes.txt', 'text/plain'), file('cat.png', 'image/png')])

    await waitFor(() => expect(cards()).toHaveLength(1))
    expect(names()).toEqual(['cat'])
    // OP-007: the old toast said "2 photos added" because it counted skipped files.
    expect(screen.getByText('1 photo added, 1 skipped (not an image)')).toBeInTheDocument()
  })

  it('uses the singular in the toast for one file', async () => {
    const user = setup()
    renderApp()
    await user.upload(fileInput(), file('one.png', 'image/png'))
    expect(await screen.findByText('1 photo added')).toBeInTheDocument()
    expect(screen.getByText('1 photo')).toBeInTheDocument()
  })

  it('the Add photos button in the top bar opens the file picker', async () => {
    const user = setup()
    renderApp()
    const click = vi.spyOn(fileInput(), 'click')
    await user.click(screen.getAllByRole('button', { name: 'Add photos' })[0]) // top bar button precedes the empty-state one
    expect(click).toHaveBeenCalledOnce()
  })
})

describe('persistence', () => {
  it('loads the library from localStorage', () => {
    seedLibrary([photo({ id: 'a', name: 'Alpha' }), photo({ id: 'b', name: 'Beta' })])
    renderApp()
    expect(names()).toEqual(['Alpha', 'Beta'])
    expect(screen.getByText('2 photos in your local library')).toBeInTheDocument()
  })

  it('writes added photos to openphotos.library', async () => {
    const user = setup()
    renderApp()
    await user.upload(fileInput(), file('beach.jpg', 'image/jpeg'))
    await waitFor(() => expect(stored()).toHaveLength(1))
    expect(stored()[0]).toEqual({
      id: 'id-1',
      name: 'beach',
      url: 'data:image/jpeg;base64,beach.jpg',
      createdAt: 1_700_000_000_000,
      favorite: false,
      album: 'Imports',
    })
  })

  it('writes favorite and remove changes', async () => {
    const user = setup()
    seedLibrary([photo({ id: 'a', name: 'Alpha' }), photo({ id: 'b', name: 'Beta' })])
    renderApp()
    await user.click(screen.getAllByRole('button', { name: 'Add to favorites' })[0])
    expect(stored().find((p) => p.id === 'a')?.favorite).toBe(true)

    await user.click(screen.getByRole('checkbox', { name: 'Select Beta' }))
    await user.click(screen.getByRole('button', { name: 'Remove' }))
    expect(stored().map((p) => p.id)).toEqual(['a'])
  })

  it('an emptied library is stored as an empty array', async () => {
    const user = setup()
    seedLibrary([photo({ id: 'a', name: 'Alpha' })])
    renderApp()
    await user.click(screen.getByRole('checkbox', { name: 'Select Alpha' }))
    await user.click(screen.getByRole('button', { name: 'Remove' }))
    expect(stored()).toEqual([])
  })
})
