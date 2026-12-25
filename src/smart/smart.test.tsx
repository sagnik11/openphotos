import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import { EMPTY_FILTERS, nextDay, previousDay, type FilterState } from '../filters/model'
import { navLink, renderApp, where } from '../test/renderApp'
import { mockServer, signedInRoutes } from '../test/server'
import { fromSaved, searchOf, smartAlbumLink, toSaved, type SmartAlbum } from './api'

// Smart albums (OP-066). Saving, the live page and changing the filter are in e2e/smart-albums.spec.ts.

const GONE = '018f0000-0000-7000-8000-000000000001'
const smart = (over: Partial<SmartAlbum> = {}): SmartAlbum => ({ id: 's1', name: 'Alps', filter: { years: [2024] }, sort: 'taken-desc', missingAlbums: [], ...over })

describe('the saved filter', () => {
  const everything: FilterState = {
    q: 'beach',
    years: [2024, 2023],
    months: ['2024-06'],
    from: '2024-01-01',
    to: '2024-02-29',
    onThisDay: '12-20',
    kinds: ['video', 'raw'],
    makes: ['Canon'],
    models: ['EOS R5'],
    lenses: ['', 'RF, 50mm'],
    places: ['1271157', 'none'],
    location: 'without',
    fileTypes: ['image/heic'],
    orientations: ['portrait'],
    uploadedBy: [GONE],
    albums: [GONE],
    personIds: [GONE, '018f0000-0000-7000-8000-000000000002'],
    peopleMatch: 'all',
    tagIds: [GONE, '018f0000-0000-7000-8000-000000000002'],
    tagsMatch: 'all',
    sort: 'size-desc',
  }

  it('comes back as the same bar, whatever is chosen', () => {
    for (const state of [everything, { ...EMPTY_FILTERS, location: 'with' as const }, { ...EMPTY_FILTERS, from: '2023-12-31' }]) {
      expect(fromSaved({ filter: toSaved(state, false), sort: state.sort })).toEqual(state)
    }
    // Every field is in it, so a new one cannot be forgotten here.
    for (const [field, empty] of Object.entries(EMPTY_FILTERS)) expect(everything[field as keyof FilterState]).not.toEqual(empty)
  })

  it('has the search without its spaces, and says when it is of Favorites', () => {
    expect(toSaved({ ...EMPTY_FILTERS, q: ' sea ' }, true)).toEqual({ q: 'sea', favorite: true })
    expect(toSaved({ ...EMPTY_FILTERS, q: '  ' }, false)).toEqual({})
    expect(searchOf({ ...EMPTY_FILTERS, q: 'sea ' })).toBe('q=sea')
  })

  it('falls back to the usual order for one it does not know', () => {
    expect(fromSaved(smart({ sort: 'album' })).sort).toBe('taken-desc')
    expect(smartAlbumLink(smart())).toEqual({ pathname: '/albums/smart/s1', search: 'y=2024' })
  })

  it('goes back a day over the end of a month and a year', () => {
    expect(['2024-03-01', '2024-01-01', '0001-01-02'].map(previousDay)).toEqual(['2024-02-29', '2023-12-31', '0001-01-01'])
    expect(nextDay(previousDay('2023-03-01'))).toBe('2023-03-01')
  })
})

const serve = (list: () => { status?: number; body?: unknown }, more: Parameters<typeof mockServer>[0] = {}) =>
  mockServer({ ...signedInRoutes(), 'GET /api/smart-albums': list, ...more })

describe('the list on the Albums page', () => {
  it('says what is in each one', async () => {
    serve(() => ({
      body: [smart(), smart({ id: 's2', name: 'Loved', filter: { favorite: true, kinds: ['raw'], placeIds: ['12', 'none'], albumIds: [GONE], tagIds: [GONE] } })],
    }))
    renderApp('/albums')
    const section = await screen.findByRole('region', { name: 'Smart albums' })
    expect(within(section).getByRole('link', { name: /Alps/ })).toHaveAttribute('href', '/albums/smart/s1?y=2024')
    // Without the counts there is no name for a place or an unknown album: the filter's name stands for it.
    expect(within(section).getByRole('link', { name: /Loved/ })).toHaveTextContent('LovedFavorites · Type: RAW · Place · Place: No location · Album · Tags')
  })

  it('is not there without any, nor with a server that has none', async () => {
    const server = serve(() => ({ status: 404, body: { detail: 'Not Found' } }))
    renderApp('/albums')
    await waitFor(() => expect(server.find('GET', '/api/smart-albums')).toHaveLength(1))
    expect(await screen.findByRole('heading', { name: 'No albums yet' })).toBeInTheDocument()
    expect(screen.queryByText(/smart album/i)).toBeNull()
  })

  it('can be asked for again when it did not load', async () => {
    const user = userEvent.setup()
    let up = false
    serve(() => (up ? { body: [smart()] } : { status: 500, body: {} }))
    renderApp('/albums')
    const failed = await screen.findByText('Your smart albums could not be loaded.')
    up = true
    await user.click(within(failed.closest('[role="alert"]') as HTMLElement).getByRole('button'))
    expect(await screen.findByRole('link', { name: /Alps/ })).toBeInTheDocument()
  })
})

describe('the page', () => {
  it('says when the smart album does not exist', async () => {
    serve(() => ({ body: [] }))
    renderApp('/albums/smart/s1')
    expect(await screen.findByRole('heading', { name: 'This smart album does not exist' })).toBeInTheDocument()
  })

  it('does not show the whole library when an album in the filter is gone', async () => {
    const user = userEvent.setup()
    serve(() => ({ body: [smart({ filter: { years: [2024], albumIds: [GONE] }, missingAlbums: [GONE] })] }))
    renderApp('/albums/smart/s1')
    expect(await screen.findByRole('heading', { name: 'An album in this filter is gone' })).toBeInTheDocument()
    expect(where().search).toBe(`?y=2024&album=${GONE}`)
    await user.click(screen.getByRole('button', { name: 'Show without it' }))
    await waitFor(() => expect(where().search).toBe('?y=2024'))
    expect(await screen.findByRole('button', { name: 'Save changes' })).toBeInTheDocument()
  })

  it('stays open when renaming fails, and deletes without touching photos', async () => {
    const user = userEvent.setup()
    let up = false
    const server = serve(() => ({ body: [smart()] }), {
      'PATCH /api/smart-albums/s1': ({ body }) => (up ? { body: smart(body as Partial<SmartAlbum>) } : { status: 500, body: {} }),
      'DELETE /api/smart-albums/s1': { status: 204 },
    })
    renderApp('/albums/smart/s1')
    await user.click(await screen.findByRole('button', { name: 'Rename album' }))
    const dialog = screen.getByRole('dialog', { name: 'Rename album' })
    await user.clear(within(dialog).getByRole('textbox'))
    await user.type(within(dialog).getByRole('textbox'), 'Mountains')
    await user.click(within(dialog).getByRole('button', { name: 'Save' }))
    expect(await screen.findByText('That could not be saved. Try again.')).toBeInTheDocument()
    up = true
    await user.click(within(dialog).getByRole('button', { name: 'Save' }))
    expect(await screen.findByRole('heading', { name: 'Mountains' })).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Delete album' }))
    const sure = screen.getByRole('dialog', { name: 'Delete “Mountains”?' })
    expect(sure).toHaveTextContent('The photos stay in your library.')
    await user.click(within(sure).getByRole('button', { name: 'Delete album' }))
    await waitFor(() => expect(where()).toMatchObject({ pathname: '/albums', search: '' }))
    expect(server.find('DELETE', '/api/smart-albums/s1')).toHaveLength(1)
  })

  it('keeps its search to itself', async () => {
    serve(() => ({ body: [smart({ filter: { q: 'beach' } })] }))
    renderApp('/albums/smart/s1')
    await waitFor(() => expect(where().search).toBe('?q=beach'))
    expect(navLink('Photos')).toHaveAttribute('href', '/')
  })
})
