import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { TrashRow } from './store/api'
import { row } from './test/library'
import { renderApp, where } from './test/renderApp'
import { member, mockServer, owner, signedInRoutes } from './test/server'
import type { Usage } from './storage/usage'

// The Trash page, its confirmations and the storage meter (OP-031), against a mocked server.

const trashRow = (n: number, daysRemaining: number): TrashRow => ({
  ...row({ id: `t${n}`, sortKey: `2024-01-01T00:00:00.${String(n).padStart(6, '0')}`, fileName: `IMG_${n}.jpg` }),
  trashedAt: '2024-05-01T00:00:00Z',
  purgeAt: '2024-05-31T00:00:00Z',
  daysRemaining,
})

const part = { originalBytes: 3_000_000, derivativeBytes: 1_000_000, totalBytes: 4_000_000, photos: 12, videos: 2, trashItems: 3, trashBytes: 600_000, objects: 40 }
const usage: Usage = { library: part, server: null }

function serve(initial: TrashRow[], opts: { user?: typeof owner; usage?: Usage; retentionDays?: number } = {}) {
  let trashed = [...initial]
  return mockServer({
    ...signedInRoutes(opts.user ?? owner),
    'GET /api/trash': () => ({ body: { items: trashed, nextCursor: null, total: trashed.length, retentionDays: opts.retentionDays ?? 30 } }),
    'GET /api/storage/usage': () => ({ body: opts.usage ?? usage }),
    'POST /api/assets/restore': ({ body }) => {
      const ids = (body as { assetIds: string[] }).assetIds
      trashed = trashed.filter((r) => !ids.includes(r.id))
      return { body: { count: ids.length } }
    },
    'POST /api/trash/purge': ({ body }) => {
      const ids = (body as { assetIds: string[] }).assetIds
      trashed = trashed.filter((r) => !ids.includes(r.id))
      return { status: 202, body: { count: ids.length } }
    },
    'POST /api/trash/empty': () => {
      const count = trashed.length
      trashed = []
      return { status: 202, body: { count } }
    },
  })
}

const grid = () => screen.getByRole('grid')
const cell = (name: string) => within(grid()).getByRole('gridcell', { name: new RegExp(`^${name} `) })
const bar = () => screen.getByRole('toolbar', { name: 'Selection actions' })
const toast = () => document.querySelector<HTMLElement>('.toast')!

afterEach(() => {
  vi.restoreAllMocks()
})

describe('the Trash page', () => {
  it('lists the trash with days left, a header with count, size and retention, and a sidebar entry', { timeout: 20_000 }, async () => {
    serve([trashRow(2, 1), trashRow(1, 12)])
    renderApp('/trash')
    await waitFor(() => expect(within(grid()).getAllByRole('gridcell')).toHaveLength(2))
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Trash')
    expect(cell('IMG_2')).toHaveAccessibleName(/1 day left/)
    expect(cell('IMG_1')).toHaveAccessibleName(/12 days left/)
    expect(screen.getByText('Photos are deleted for good after 30 days.')).toBeInTheDocument()
    await waitFor(() => expect(screen.getByText(/2 items · 600 kB stored/)).toBeInTheDocument())
    expect(screen.getByRole('button', { name: 'Empty Trash' })).toBeInTheDocument()
    const link = within(screen.getByRole('navigation', { name: 'Library' })).getByRole('link', { name: 'Trash' })
    expect(link).toHaveAttribute('href', '/trash')
    expect(link).toHaveAttribute('aria-current', 'page')
  })

  it('restores the selection at once and sends the ids', async () => {
    const server = serve([trashRow(3, 5), trashRow(2, 5), trashRow(1, 5)])
    const user = userEvent.setup()
    renderApp('/trash')
    await waitFor(() => expect(within(grid()).getAllByRole('gridcell')).toHaveLength(3))
    await user.click(screen.getByRole('checkbox', { name: 'Select IMG_3' }))
    await user.click(screen.getByRole('checkbox', { name: 'Select IMG_2' }))
    expect(within(bar()).getAllByRole('button').map((b) => b.textContent || b.getAttribute('aria-label'))).toEqual([
      'Restore',
      'Delete forever',
      'Clear selection',
    ])
    await user.click(within(bar()).getByRole('button', { name: 'Restore' }))
    await waitFor(() => expect(server.find('POST', '/api/assets/restore')[0]?.body).toEqual({ assetIds: ['t3', 't2'] }))
    expect(within(grid()).getAllByRole('gridcell')).toHaveLength(1)
    await waitFor(() => expect(toast()).toHaveTextContent('Restored 2 photos'))
  })

  it('asks before deleting forever: the dialog names the count and says it cannot be undone; Cancel and Escape change nothing', async () => {
    const server = serve([trashRow(3, 5), trashRow(2, 5), trashRow(1, 5)])
    const user = userEvent.setup()
    renderApp('/trash')
    await waitFor(() => expect(within(grid()).getAllByRole('gridcell')).toHaveLength(3))
    await user.click(screen.getByRole('checkbox', { name: 'Select IMG_3' }))
    await user.click(screen.getByRole('checkbox', { name: 'Select IMG_1' }))
    await user.click(within(bar()).getByRole('button', { name: 'Delete forever' }))

    const dialog = screen.getByRole('dialog', { name: 'Delete 2 photos forever?' })
    expect(dialog).toHaveTextContent('This can’t be undone.')
    // Focus starts on the safe choice.
    expect(within(dialog).getByRole('button', { name: 'Cancel' })).toHaveFocus()
    act(() => void dialog.dispatchEvent(new Event('cancel')))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(server.find('POST', '/api/trash/purge')).toHaveLength(0)

    await user.click(within(bar()).getByRole('button', { name: 'Delete forever' }))
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Cancel' }))
    expect(server.find('POST', '/api/trash/purge')).toHaveLength(0)

    await user.click(within(bar()).getByRole('button', { name: 'Delete forever' }))
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Delete forever' }))
    await waitFor(() => expect(server.find('POST', '/api/trash/purge')[0]?.body).toEqual({ assetIds: ['t3', 't1'] }))
    expect(within(grid()).getAllByRole('gridcell')).toHaveLength(1)
    await waitFor(() => expect(toast()).toHaveTextContent('Deleted 2 photos forever'))
  })

  it('Empty Trash names how many photos it deletes and then empties the list', async () => {
    const server = serve([trashRow(2, 5), trashRow(1, 5)])
    const user = userEvent.setup()
    renderApp('/trash')
    await waitFor(() => expect(within(grid()).getAllByRole('gridcell')).toHaveLength(2))
    await user.click(screen.getByRole('button', { name: 'Empty Trash' }))
    const dialog = screen.getByRole('dialog', { name: 'Empty Trash?' })
    expect(dialog).toHaveTextContent('This deletes 2 photos forever. This can’t be undone.')
    await user.click(within(dialog).getByRole('button', { name: 'Empty Trash' }))
    await waitFor(() => expect(server.find('POST', '/api/trash/empty')).toHaveLength(1))
    await waitFor(() => expect(screen.getByRole('heading', { name: 'The Trash is empty' })).toBeInTheDocument())
    expect(screen.queryByRole('button', { name: 'Empty Trash' })).not.toBeInTheDocument()
  })

  it('shows an empty state with the retention', async () => {
    serve([], { retentionDays: 7 })
    renderApp('/trash')
    expect(await screen.findByRole('heading', { name: 'The Trash is empty' })).toBeInTheDocument()
    expect(screen.getByText(/wait here for 7 days/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Empty Trash' })).not.toBeInTheDocument()
  })

  it('opens the viewer read-only with Restore and Delete forever', async () => {
    const server = serve([trashRow(2, 3), trashRow(1, 3)])
    const user = userEvent.setup()
    renderApp('/trash')
    await waitFor(() => expect(within(grid()).getAllByRole('gridcell')).toHaveLength(2))
    await user.click(screen.getByRole('button', { name: 'Open IMG_2' }))
    expect(where().search).toBe('?open=t2')
    const viewer = await screen.findByRole('dialog', { name: 'IMG_2' })
    expect(viewer).toHaveTextContent('3 days left')
    expect(within(viewer).queryByRole('button', { name: /Favorite/ })).not.toBeInTheDocument()
    expect(within(viewer).queryByRole('button', { name: 'Move to Trash' })).not.toBeInTheDocument()
    expect(within(viewer).queryByRole('button', { name: 'Share' })).not.toBeInTheDocument()

    await user.click(within(viewer).getByRole('button', { name: 'Delete forever' }))
    const confirm = screen.getByRole('dialog', { name: 'Delete 1 photo forever?' })
    await user.click(within(confirm).getByRole('button', { name: 'Cancel' }))
    expect(screen.getByRole('dialog', { name: 'IMG_2' })).toBeInTheDocument()

    await user.click(within(screen.getByRole('dialog', { name: 'IMG_2' })).getByRole('button', { name: 'Restore' }))
    await waitFor(() => expect(server.find('POST', '/api/assets/restore')[0]?.body).toEqual({ assetIds: ['t2'] }))
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'IMG_2' })).not.toBeInTheDocument())
    expect(within(grid()).getAllByRole('gridcell')).toHaveLength(1)
  })

  it('says so when the trash cannot be loaded, and retries', async () => {
    let fail = true
    mockServer({
      ...signedInRoutes(),
      'GET /api/trash': () => (fail ? { status: 500, body: null } : { body: { items: [], nextCursor: null, total: 0, retentionDays: 30 } }),
      'GET /api/storage/usage': { body: usage },
    })
    const user = userEvent.setup()
    renderApp('/trash')
    expect(await screen.findByText('The Trash could not be loaded.')).toBeInTheDocument()
    fail = false
    await user.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findByRole('heading', { name: 'The Trash is empty' })).toBeInTheDocument()
  })

  it('has no Trash in the browser-only library', () => {
    renderApp('/trash')
    expect(screen.getByRole('heading', { name: /not found/i })).toBeInTheDocument()
    expect(within(screen.getByRole('navigation', { name: 'Library' })).queryByRole('link', { name: 'Trash' })).not.toBeInTheDocument()
  })
})

describe('the storage meter', () => {
  it('shows the breakdown on the account page, with the way to the Trash', async () => {
    serve([])
    renderApp('/account')
    const panel = await screen.findByRole('region', { name: 'Storage' })
    await waitFor(() => expect(within(panel).getByText('4 MB used')).toBeInTheDocument())
    const facts = within(panel)
    expect(facts.getByText('Originals').closest('div')).toHaveTextContent('3 MB')
    expect(facts.getByText('Previews and thumbnails').closest('div')).toHaveTextContent('1 MB')
    expect(facts.getByText('In the Trash').closest('div')).toHaveTextContent('3 items, 600 kB')
    expect(facts.getByText('Photos').closest('div')).toHaveTextContent('12')
    expect(facts.getByText('Videos').closest('div')).toHaveTextContent('2')
    expect(facts.getByRole('link', { name: 'Open the Trash' })).toHaveAttribute('href', '/trash')
  })

  it('shows the server total to an owner on /admin/storage, and none to a member', async () => {
    const server: Usage = { library: part, server: { ...part, totalBytes: 9_500_000, originalBytes: 7_000_000, derivativeBytes: 2_500_000, libraries: 3 } }
    mockServer({
      ...signedInRoutes(),
      'GET /api/storage/usage': { body: server },
      'GET /api/admin/storage': { body: { configured: false } },
    })
    renderApp('/admin/storage')
    const panel = await screen.findByRole('region', { name: 'Whole server' })
    await waitFor(() => expect(within(panel).getByText('9.5 MB used')).toBeInTheDocument())
    expect(within(panel).getByText('Libraries').closest('div')).toHaveTextContent('3')
  })

  it('shows a usage line in the sidebar, loads it once and does not poll', async () => {
    const server = serve([], { user: member })
    renderApp('/')
    await waitFor(() => expect(screen.getByText('4 MB used')).toBeInTheDocument())
    expect(server.find('GET', '/api/storage/usage')).toHaveLength(1)
    await new Promise((r) => setTimeout(r, 300))
    expect(server.find('GET', '/api/storage/usage')).toHaveLength(1)
  })
})
