import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import type { AssetRow } from './store/api'
import { row } from './test/library'
import { renderApp } from './test/renderApp'
import { mockServer, signedInRoutes } from './test/server'

// Correcting dates (OP-042) from the selection bar, against a mocked server.

const library = (n: number) =>
  Array.from({ length: n }, (_, i) =>
    row({
      id: `p${n - i}`,
      sortKey: `2023-07-14T10:02:00.${String(n - i).padStart(6, '0')}`,
      takenAt: { local: '2023-07-14T10:02:00', tzOffsetMin: 120, source: 'exif' },
      fileName: `IMG_${n - i}.jpg`,
    }),
  )

function serve(rows: AssetRow[], dates: (body: unknown) => { status?: number; body?: unknown }) {
  return mockServer({
    ...signedInRoutes(),
    'GET /api/library': { body: { assets: rows.length, favorites: 0, albums: 0, syncToken: '1' } },
    'GET /api/assets': { body: { items: rows, nextCursor: null, syncToken: '1' } },
    'POST /api/assets/dates': ({ body }) => dates(body),
  })
}

const grid = () => screen.getByRole('grid')
const bar = () => screen.getByRole('toolbar', { name: 'Selection actions' })

async function selectTwo(user: ReturnType<typeof userEvent.setup>) {
  await waitFor(() => expect(within(grid()).getAllByRole('gridcell')).toHaveLength(3))
  await user.click(screen.getByRole('checkbox', { name: 'Select IMG_3' }))
  await user.click(screen.getByRole('checkbox', { name: 'Select IMG_2' }))
}

describe('Edit date from the selection bar', () => {
  it('shifts a selection with a live preview and sends one bulk request', async () => {
    const server = serve(library(3), () => ({ body: { count: 2, skipped: [], syncToken: '2' } }))
    const user = userEvent.setup()
    renderApp('/')
    await selectTwo(user)
    await user.click(within(bar()).getByRole('button', { name: 'Edit date' }))

    const dialog = await screen.findByRole('dialog', { name: 'Edit date and time of 2 photos' })
    await user.click(within(dialog).getByRole('radio', { name: /Shift by an amount/ }))
    const preview = within(dialog).getByTestId('date-preview')
    expect(preview).toHaveTextContent(/2 photos: .*10:02.* → .*11:02/)
    await user.clear(within(dialog).getByLabelText('Hours'))
    await user.type(within(dialog).getByLabelText('Hours'), '-3')
    expect(preview).toHaveTextContent(/→ .*7:02/)

    await user.click(within(dialog).getByRole('button', { name: 'Change date' }))
    await waitFor(() => expect(server.find('POST', '/api/assets/dates')).toHaveLength(1))
    expect(server.find('POST', '/api/assets/dates')[0]!.body).toEqual({ assetIds: ['p3', 'p2'], mode: 'shift', days: 0, hours: -3, minutes: 0 })
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(screen.getByText('Changed the date of 2 photos')).toBeInTheDocument()
  })

  it('says what is wrong instead of sending, and shows a server refusal in the dialog', async () => {
    const server = serve(library(3), () => ({ status: 422, body: { detail: [] } }))
    const user = userEvent.setup()
    renderApp('/')
    await selectTwo(user)
    await user.click(within(bar()).getByRole('button', { name: 'Edit date' }))
    const dialog = await screen.findByRole('dialog')
    await user.clear(within(dialog).getByLabelText('Date and time'))
    await user.click(within(dialog).getByRole('button', { name: 'Change date' }))
    expect(await within(dialog).findAllByText('Enter a valid date and time.')).not.toHaveLength(0)
    expect(server.find('POST', '/api/assets/dates')).toHaveLength(0)

    await user.type(within(dialog).getByLabelText('Date and time'), '2022-02-02T02:02:00')
    await user.click(within(dialog).getByRole('button', { name: 'Change date' }))
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('The server did not accept that date.')
    expect(screen.getByRole('dialog')).toBeInTheDocument()
  })

  it('changes only the zone, keeping the moment, and reverts to the original date', async () => {
    const edited = library(3).map((r) => (r.id === 'p3' ? { ...r, takenAt: { ...r.takenAt, source: 'user' }, takenAtOriginal: { local: '2020-01-01T00:00:00', tzOffsetMin: 0, source: 'exif' } } : r))
    const server = serve(edited, () => ({ body: { count: 2, skipped: [], syncToken: '2' } }))
    const user = userEvent.setup()
    renderApp('/')
    await selectTwo(user)
    await user.click(within(bar()).getByRole('button', { name: 'Edit date' }))
    const dialog = await screen.findByRole('dialog')
    await user.click(within(dialog).getByRole('radio', { name: 'Change the time zone only' }))
    await user.selectOptions(within(dialog).getByLabelText('Time zone'), 'Asia/Tokyo')
    await user.click(within(dialog).getByRole('radio', { name: /Keep the moment/ }))
    expect(within(dialog).getByTestId('date-preview')).toHaveTextContent(/→ .*5:02.*PM.*UTC\+09:00/)
    await user.click(within(dialog).getByRole('button', { name: 'Change date' }))
    await waitFor(() => expect(server.find('POST', '/api/assets/dates')).toHaveLength(1))
    expect(server.find('POST', '/api/assets/dates')[0]!.body).toEqual({ assetIds: ['p3', 'p2'], mode: 'zone', timeZone: 'Asia/Tokyo', keep: 'instant' })

    await selectTwo(user) // the selection cleared when the edit went through
    await user.click(within(bar()).getByRole('button', { name: 'Edit date' }))
    const again = await screen.findByRole('dialog')
    await user.click(within(again).getByRole('button', { name: 'Revert to original date' }))
    await waitFor(() => expect(server.find('POST', '/api/assets/dates')).toHaveLength(2))
    expect(server.find('POST', '/api/assets/dates')[1]!.body).toEqual({ assetIds: ['p3', 'p2'], mode: 'revert' })
    expect(await screen.findByText('Restored the original date of 2 photos')).toBeInTheDocument()
  })
})
