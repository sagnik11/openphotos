import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { LONG_PRESS_MS } from './components/PhotoCard'
import type { AlbumRow, AssetRow } from './store/api'
import { row } from './test/library'
import { renderApp, where } from './test/renderApp'
import { mockServer, signedInRoutes } from './test/server'

// Selection, the selection bar and albums on the server library (OP-040, OP-041), against a mocked server.

const library = (n: number) =>
  Array.from({ length: n }, (_, i) =>
    row({ id: `p${n - i}`, sortKey: `2024-01-01T00:00:00.${String(n - i).padStart(6, '0')}`, fileName: `IMG_${n - i}.jpg` }),
  )

/** Adds a route to a running mock server; returns the bodies it received. */
function mockServerRoute(server: ReturnType<typeof mockServer>, key: string, reply: { status?: number; body?: unknown }) {
  const bodies: unknown[] = []
  server.routes[key] = (call) => {
    bodies.push(call.body)
    return reply
  }
  return () => bodies
}

function album(id: string, name: string, count: number): AlbumRow {
  return { id, name, count, cover: null, coverAssetId: null, createdAt: '2024-01-01T00:00:00Z', updatedAt: '2024-01-01T00:00:00Z' }
}

function serve(rows: AssetRow[], albums: AlbumRow[] = [], members: Record<string, string[]> = {}) {
  let live = [...rows]
  let restored: AssetRow[] = []
  return mockServer({
    ...signedInRoutes(),
    'GET /api/library': () => ({ body: { assets: live.length, favorites: live.filter((r) => r.favorite).length, albums: albums.length, syncToken: '1' } }),
    'GET /api/assets': ({ query }) => {
      const id = query.get('album')
      const items = id ? live.filter((r) => members[id]?.includes(r.id)) : live
      return { body: { items, nextCursor: null, syncToken: '1' } }
    },
    'GET /api/albums': () => ({ body: albums }),
    'POST /api/albums': ({ body }) => {
      const b = body as { name: string; assetIds: string[] }
      const created = album(`al${albums.length + 1}`, b.name, b.assetIds.length)
      albums.push(created)
      members[created.id] = b.assetIds
      return { status: 201, body: created }
    },
    'POST /api/assets/trash': ({ body }) => {
      const ids = (body as { assetIds: string[] }).assetIds
      live = live.filter((r) => !ids.includes(r.id))
      return { body: { count: ids.length } }
    },
    'POST /api/assets/restore': ({ body }) => {
      const ids = (body as { assetIds: string[] }).assetIds
      restored = rows.filter((r) => ids.includes(r.id)).map((r) => ({ ...r, rev: r.rev + 1 }))
      live = [...live, ...restored].sort((a, b) => (a.sortKey < b.sortKey ? 1 : -1))
      return { body: { count: ids.length } }
    },
    'GET /api/changes': () => ({ body: { assets: restored, removedAssets: [], albums: [], removedAlbums: [], next: '2', more: false } }),
    'PUT /api/assets/p3/favorite': () => ({ body: { ...rows.find((r) => r.id === 'p3')!, favorite: true, rev: 2 } }),
    'PUT /api/assets/p2/favorite': () => ({ body: { ...rows.find((r) => r.id === 'p2')!, favorite: true, rev: 2 } }),
    'POST /api/albums/al1/assets': ({ body }) => {
      members.al1 = [...(members.al1 ?? []), ...(body as { assetIds: string[] }).assetIds]
      albums[0] = { ...albums[0]!, count: members.al1.length }
      return { body: { count: 1 } }
    },
    'POST /api/albums/al1/assets/remove': ({ body }) => {
      const ids = (body as { assetIds: string[] }).assetIds
      members.al1 = members.al1!.filter((id) => !ids.includes(id))
      albums[0] = { ...albums[0]!, count: members.al1.length }
      return { body: { count: ids.length } }
    },
    'PATCH /api/albums/al1': ({ body }) => {
      const b = body as { coverAssetId: string }
      albums[0] = { ...albums[0]!, coverAssetId: b.coverAssetId, cover: { assetId: b.coverAssetId, thumb: 't1' } }
      return { body: albums[0] }
    },
  })
}

const grid = () => screen.getByRole('grid')
/** A tile by its photo's name (its accessible name goes on with the date). */
const cell = (name: string) => within(grid()).getByRole('gridcell', { name: new RegExp(`^${name} `) })
const nameOf = (tile: HTMLElement) => tile.getAttribute('aria-label')!.split(' ')[0]
const selectedNames = () =>
  within(grid())
    .getAllByRole('gridcell')
    .filter((c) => c.getAttribute('aria-selected') === 'true')
    .map(nameOf)
const toast = () => document.querySelector<HTMLElement>('.toast')!
const bar = () => screen.getByRole('toolbar', { name: 'Selection actions' })

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('selection in the server grid', () => {
  it('is one tab stop; arrows move, Space selects, Shift+arrow extends, Ctrl+A selects all, Escape clears', async () => {
    serve(library(5))
    const user = userEvent.setup()
    renderApp('/')
    await waitFor(() => expect(within(grid()).getAllByRole('gridcell')).toHaveLength(5))
    expect(grid()).toHaveAttribute('aria-multiselectable', 'true')
    const tabStops = within(grid())
      .getAllByRole('gridcell')
      .filter((c) => c.tabIndex === 0)
    expect(tabStops.map(nameOf)).toEqual(['IMG_5'])
    // The tile's own buttons are not tab stops.
    expect(within(cell('IMG_5')).getByRole('button', { name: 'Open IMG_5' })).toHaveAttribute('tabindex', '-1')

    act(() => cell('IMG_5').focus())
    await user.keyboard('{ArrowDown}')
    expect(cell('IMG_4')).toHaveFocus()
    expect(cell('IMG_4')).toHaveAttribute('tabindex', '0')
    await user.keyboard(' ')
    expect(selectedNames()).toEqual(['IMG_4'])
    expect(screen.getByText('1 selected')).toBeInTheDocument()
    await user.keyboard('{Shift>}{ArrowDown}{ArrowDown}{/Shift}')
    expect(selectedNames()).toEqual(['IMG_4', 'IMG_3', 'IMG_2'])
    expect(cell('IMG_2')).toHaveFocus()
    await user.keyboard('{Control>}{End}{/Control}')
    expect(cell('IMG_1')).toHaveFocus()

    await user.keyboard('{Control>}a{/Control}')
    expect(selectedNames()).toHaveLength(5)
    expect(screen.getByText('5 selected')).toBeInTheDocument()
    await user.keyboard('{Escape}')
    expect(selectedNames()).toEqual([])
    expect(screen.queryByRole('toolbar')).not.toBeInTheDocument()
  })

  it('Enter opens the viewer; while selecting, a click selects instead of opening, and Shift-click selects a range', async () => {
    serve(library(5))
    const user = userEvent.setup()
    renderApp('/')
    await waitFor(() => expect(within(grid()).getAllByRole('gridcell')).toHaveLength(5))
    act(() => cell('IMG_3').focus())
    await user.keyboard('{Enter}')
    expect(where().search).toBe('?open=p3')
    await user.click(screen.getByRole('button', { name: 'Close photo' }))

    await user.click(screen.getByRole('checkbox', { name: 'Select IMG_5' }))
    expect(screen.getByRole('checkbox', { name: 'Select IMG_5' })).toHaveAttribute('aria-checked', 'true')
    await user.click(screen.getByRole('button', { name: 'Open IMG_4' }))
    expect(where().search).toBe('')
    expect(selectedNames()).toEqual(['IMG_5', 'IMG_4'])
    await user.keyboard('{Shift>}')
    await user.click(screen.getByRole('button', { name: 'Open IMG_1' }))
    await user.keyboard('{/Shift}')
    expect(selectedNames()).toEqual(['IMG_5', 'IMG_4', 'IMG_3', 'IMG_2', 'IMG_1'])
  })

  it('a long press on touch selects the tile and swallows the click that follows', async () => {
    serve(library(3))
    renderApp('/')
    await waitFor(() => expect(within(grid()).getAllByRole('gridcell')).toHaveLength(3))
    vi.useFakeTimers()
    const open = screen.getByRole('button', { name: 'Open IMG_2' })
    fireEvent.pointerDown(open, { pointerType: 'touch', isPrimary: true, clientX: 10, clientY: 10 })
    act(() => vi.advanceTimersByTime(LONG_PRESS_MS + 10))
    fireEvent.pointerUp(open, { pointerType: 'touch', isPrimary: true })
    fireEvent.click(open)
    vi.useRealTimers()
    expect(selectedNames()).toEqual(['IMG_2'])
    expect(where().search).toBe('')
    // A finger that moves is scrolling, not pressing.
    vi.useFakeTimers()
    const other = screen.getByRole('button', { name: 'Open IMG_3' })
    fireEvent.pointerDown(other, { pointerType: 'touch', isPrimary: true, clientX: 10, clientY: 10 })
    fireEvent.pointerMove(other, { pointerType: 'touch', isPrimary: true, clientX: 10, clientY: 60 })
    act(() => vi.advanceTimersByTime(LONG_PRESS_MS + 10))
    vi.useRealTimers()
    expect(selectedNames()).toEqual(['IMG_2'])
  })
})

describe('the selection bar on a server', () => {
  it('favorites, adds to a new album, and moves to the trash after asking, with a toast that can undo it', async () => {
    const server = serve(library(3))
    const user = userEvent.setup()
    renderApp('/')
    await waitFor(() => expect(within(grid()).getAllByRole('gridcell')).toHaveLength(3))
    await user.click(screen.getByRole('checkbox', { name: 'Select IMG_3' }))
    await user.click(screen.getByRole('checkbox', { name: 'Select IMG_2' }))
    expect(within(bar()).getAllByRole('button').map((b) => b.textContent || b.getAttribute('aria-label'))).toEqual([
      'Favorite',
      'Add to album',
      'Edit date',
      'Set location',
      'Tags',
      'Download',
      'Export',
      'Move to Trash',
      'Clear selection',
    ])

    await user.click(within(bar()).getByRole('button', { name: 'Favorite' }))
    await waitFor(() => expect(server.find('PUT', '/api/assets/p2/favorite')).toHaveLength(1))
    expect(server.find('PUT', '/api/assets/p3/favorite')).toHaveLength(1)
    expect(toast()).toHaveTextContent('Added 2 photos to favorites')
    expect(within(bar()).getByRole('button', { name: 'Unfavorite' })).toBeInTheDocument()

    await user.click(within(bar()).getByRole('button', { name: 'Add to album' }))
    const picker = screen.getByRole('dialog', { name: 'Add 2 photos to an album' })
    await user.type(within(picker).getByLabelText('New album name'), 'Lisbon')
    await user.click(within(picker).getByRole('button', { name: 'Create album' }))
    await waitFor(() => expect(server.find('POST', '/api/albums')[0]?.body).toEqual({ name: 'Lisbon', assetIds: ['p3', 'p2'] }))
    await waitFor(() => expect(toast()).toHaveTextContent('Added 2 photos to Lisbon'))
    expect(selectedNames()).toEqual([])

    await user.click(screen.getByRole('checkbox', { name: 'Select IMG_1' }))
    await user.click(within(bar()).getByRole('button', { name: 'Move to Trash' }))
    const confirm = screen.getByRole('dialog', { name: 'Move 1 photo to Trash?' })
    expect(server.find('POST', '/api/assets/trash')).toHaveLength(0)
    await user.click(within(confirm).getByRole('button', { name: 'Move to Trash' }))
    await waitFor(() => expect(server.find('POST', '/api/assets/trash')[0]?.body).toEqual({ assetIds: ['p1'] }))
    expect(screen.queryByRole('button', { name: 'Open IMG_1' })).not.toBeInTheDocument()
    expect(toast()).toHaveTextContent('Moved 1 photo to Trash')
    // Undo takes it back out of the trash, and the change feed brings it back to the grid.
    await user.click(within(toast()).getByRole('button', { name: 'Undo' }))
    await waitFor(() => expect(server.find('POST', '/api/assets/restore')[0]?.body).toEqual({ assetIds: ['p1'] }))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Open IMG_1' })).toBeInTheDocument())
    expect(toast()).toHaveTextContent('Restored 1 photo')
  })

  it('the toolbar is one tab stop with arrow keys between its buttons', async () => {
    serve(library(2))
    const user = userEvent.setup()
    renderApp('/')
    await waitFor(() => expect(within(grid()).getAllByRole('gridcell')).toHaveLength(2))
    await user.click(screen.getByRole('checkbox', { name: 'Select IMG_2' }))
    const buttons = within(bar()).getAllByRole('button')
    expect(buttons.filter((b) => b.tabIndex === 0)).toHaveLength(1)
    act(() => buttons[0]!.focus())
    await user.keyboard('{ArrowRight}')
    expect(buttons[1]).toHaveFocus()
    await user.keyboard('{End}')
    expect(buttons.at(-1)).toHaveFocus()
    await user.keyboard('{ArrowRight}')
    expect(buttons[0]).toHaveFocus()
  })

  it('downloads one photo by its direct link and several as one ZIP through a download link', async () => {
    const server = serve(library(3))
    const user = userEvent.setup()
    const clicks: string[] = []
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
      clicks.push(this.getAttribute('href')!)
    })
    const links = mockServerRoute(server, 'POST /api/downloads/links', { status: 201, body: { url: '/api/downloads/tok1', expiresAt: '2026-12-21T12:05:00Z' } })
    renderApp('/')
    await waitFor(() => expect(within(grid()).getAllByRole('gridcell')).toHaveLength(3))
    await user.click(screen.getByRole('checkbox', { name: 'Select IMG_2' }))
    await user.click(within(bar()).getByRole('button', { name: 'Download' }))
    expect(clicks).toEqual(['/api/assets/p2/original?download=1'])

    await user.click(screen.getByRole('checkbox', { name: 'Select IMG_3' }))
    await user.click(within(bar()).getByRole('button', { name: 'Download' }))
    await waitFor(() => expect(clicks).toHaveLength(2))
    expect(clicks[1]).toBe('/api/downloads/tok1')
    expect(links()).toEqual([{ assetIds: ['p3', 'p2'] }])
    expect(toast()).toHaveTextContent('Preparing a ZIP of 2 photos.')
  })

  it('falls back to one file at a time when the server has no ZIP endpoint', async () => {
    const server = serve(library(3))
    const user = userEvent.setup()
    const clicks: string[] = []
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
      clicks.push(this.getAttribute('href')!)
    })
    mockServerRoute(server, 'POST /api/downloads/links', { status: 404, body: { detail: 'Not Found' } })
    renderApp('/')
    await waitFor(() => expect(within(grid()).getAllByRole('gridcell')).toHaveLength(3))
    await user.click(screen.getByRole('checkbox', { name: 'Select IMG_3' }))
    await user.click(screen.getByRole('checkbox', { name: 'Select IMG_2' }))
    await user.click(within(bar()).getByRole('button', { name: 'Download' }))
    await waitFor(() => expect(clicks).toHaveLength(2), { timeout: 3000 })
    expect(clicks).toEqual(['/api/assets/p3/original?download=1', '/api/assets/p2/original?download=1'])
  })

  it('says so when the server refuses an archive that is too big', async () => {
    const server = serve(library(3))
    const user = userEvent.setup()
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    mockServerRoute(server, 'POST /api/downloads/links', { status: 413, body: { detail: { code: 'too_many_files', message: 'Too many.', limit: 2000 } } })
    renderApp('/')
    await waitFor(() => expect(within(grid()).getAllByRole('gridcell')).toHaveLength(3))
    await user.click(screen.getByRole('checkbox', { name: 'Select IMG_3' }))
    await user.click(screen.getByRole('checkbox', { name: 'Select IMG_2' }))
    await user.click(within(bar()).getByRole('button', { name: 'Download' }))
    await waitFor(() => expect(toast()).toHaveTextContent('That is more files than this server allows in one download (up to 2,000).'))
  })
})

describe('albums on a server', () => {
  it('lists albums with cover, title and count, and New album opens the new empty album', async () => {
    const server = serve(library(2), [album('al1', 'Goa', 3)])
    const user = userEvent.setup()
    renderApp('/albums')
    // Inside a retry: the start screen has a main of its own, which this one replaces.
    const card = await waitFor(() => within(screen.getByRole('main')).getByRole('link', { name: /Goa/ }))
    expect(card).toHaveTextContent('3 photos')
    await user.click(screen.getByRole('button', { name: 'New album' }))
    const dialog = screen.getByRole('dialog', { name: 'New album' })
    await user.type(within(dialog).getByLabelText('New album name'), 'Lisbon')
    await user.click(within(dialog).getByRole('button', { name: 'Create album' }))
    await waitFor(() => expect(where().pathname).toBe('/albums/al2'))
    expect(server.find('POST', '/api/albums')[0]?.body).toEqual({ name: 'Lisbon', assetIds: [] })
    expect(await screen.findByRole('heading', { name: 'This album is empty' })).toBeInTheDocument()
  })

  it('removes from the album, sets the cover from the selection and from the viewer, and adds photos with the picker', { timeout: 20_000 }, async () => {
    const server = serve(library(4), [album('al1', 'Goa', 2)], { al1: ['p4', 'p2'] })
    const user = userEvent.setup()
    renderApp('/albums/al1')
    await waitFor(() => expect(within(grid()).getAllByRole('gridcell')).toHaveLength(2))
    expect(screen.getByRole('heading', { level: 1, name: 'Goa' })).toBeInTheDocument()

    await user.click(screen.getByRole('checkbox', { name: 'Select IMG_2' }))
    await user.click(within(bar()).getByRole('button', { name: 'Use as album cover' }))
    await waitFor(() => expect(server.find('PATCH', '/api/albums/al1')[0]?.body).toEqual({ coverAssetId: 'p2' }))
    await waitFor(() => expect(toast()).toHaveTextContent('Goa has a new cover'))

    await user.click(screen.getByRole('button', { name: 'Open IMG_4' }))
    const viewer = screen.getByRole('dialog', { name: 'IMG_4' })
    await user.click(within(viewer).getByRole('button', { name: 'Use as album cover' }))
    await waitFor(() => expect(server.find('PATCH', '/api/albums/al1')[1]?.body).toEqual({ coverAssetId: 'p4' }))
    await user.click(within(viewer).getByRole('button', { name: 'Close photo' }))

    await user.click(screen.getByRole('checkbox', { name: 'Select IMG_4' }))
    await user.click(within(bar()).getByRole('button', { name: 'Remove from album' }))
    await waitFor(() => expect(server.find('POST', '/api/albums/al1/assets/remove')[0]?.body).toEqual({ assetIds: ['p4'] }))
    await waitFor(() => expect(within(grid()).getAllByRole('gridcell')).toHaveLength(1))

    await user.click(screen.getByRole('link', { name: 'Add photos' }))
    expect(where().pathname).toBe('/albums/al1/add')
    expect(screen.getByRole('heading', { level: 1, name: 'Add photos to Goa' })).toBeInTheDocument()
    await waitFor(() => expect(within(grid()).getAllByRole('gridcell')).toHaveLength(4))
    // Selection mode from the start: a tap selects.
    await user.click(screen.getByRole('button', { name: 'Open IMG_3' }))
    await user.click(screen.getByRole('button', { name: 'Open IMG_1' }))
    await user.click(within(bar()).getByRole('button', { name: 'Add 2 photos' }))
    await waitFor(() => expect(where().pathname).toBe('/albums/al1'))
    expect(server.find('POST', '/api/albums/al1/assets')[0]?.body).toEqual({ assetIds: ['p3', 'p1'] })
    await waitFor(() => expect(toast()).toHaveTextContent('Added 2 photos to Goa'))
  })

  it('adds to an album and moves to the trash from the viewer', async () => {
    const server = serve(library(3), [album('al1', 'Goa', 0)], { al1: [] })
    const user = userEvent.setup()
    renderApp('/?open=p2')
    const viewer = await screen.findByRole('dialog', { name: 'IMG_2' })
    await user.click(within(viewer).getByRole('button', { name: 'Add to album' }))
    const picker = screen.getByRole('dialog', { name: 'Add 1 photo to an album' })
    await user.click(within(picker).getByRole('button', { name: /Goa/ }))
    await waitFor(() => expect(server.find('POST', '/api/albums/al1/assets')[0]?.body).toEqual({ assetIds: ['p2'] }))

    await user.click(within(screen.getByRole('dialog', { name: 'IMG_2' })).getByRole('button', { name: 'Move to Trash' }))
    await user.click(within(screen.getByRole('dialog', { name: 'Move 1 photo to Trash?' })).getByRole('button', { name: 'Move to Trash' }))
    await waitFor(() => expect(server.find('POST', '/api/assets/trash')[0]?.body).toEqual({ assetIds: ['p2'] }))
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'IMG_2' })).not.toBeInTheDocument())
    expect(where().search).toBe('')
  })
})
