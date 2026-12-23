import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it } from 'vitest'
import type { TrashHold } from './auth/api'
import { renderApp } from './test/renderApp'
import { mockServer, signedInRoutes } from './test/server'

// The database went back to an older copy: the owner's storage page says why the trash is not emptied, and ends that.

const storage = {
  configured: true,
  source: 'database',
  provider: 's3',
  bucket: 'photos',
  prefix: '',
  region: null,
  endpoint: null,
  pathStyle: false,
  credentials: { stored: true, kind: 'access_key', hint: 'AB12' },
  locked: true,
  lastCheckAt: null,
  report: null,
}
const trashHold: TrashHold = { since: '2026-12-22T03:00:00Z', setBackTo: '2026-12-10T03:00:00Z', waiting: 3, retentionDays: 30, signs: ['backup:1'] }
const NAME = 'The Trash is not emptied for now'

function open(hold: TrashHold | null, answer: { status?: number; body?: unknown } = { status: 204 }) {
  let held = hold
  const sent: unknown[] = []
  mockServer({
    ...signedInRoutes(),
    'GET /api/admin/storage': () => ({ body: { ...storage, trashHold: held } }),
    'GET /api/admin/keys': { body: { status: 'ready', message: 'ok', keyFile: null, kitConfirmedAt: null, challenge: null } },
    'POST /api/admin/storage/trash-confirm': (request: { body?: unknown }) => {
      sent.push(request.body)
      if (answer.status === 204) held = null
      return answer
    },
  })
  renderApp('/admin/storage')
  return sent
}

it('is not mentioned normally', { timeout: 20_000 }, async () => {
  open(null)
  expect(await screen.findByRole('region', { name: 'Connected bucket' })).toBeInTheDocument()
  expect(screen.queryByRole('region', { name: NAME })).toBeNull()
})

it('says why, and asks once more before the trash is emptied by itself again', async () => {
  const user = userEvent.setup()
  const sent = open(trashHold)
  const panel = within(await screen.findByRole('region', { name: NAME }))
  expect(panel.getByText(/older copy, from about .*2026/)).toBeInTheDocument()
  expect(panel.getByText(/3 files have been in the Trash for more than 30 days/)).toBeInTheDocument()
  expect(panel.getByRole('link', { name: 'Open the Trash' })).toHaveAttribute('href', '/trash')
  await user.click(panel.getByRole('button', { name: 'The Trash is in order' }))
  expect(sent).toEqual([])
  await user.click(panel.getByRole('button', { name: 'Yes, empty it by itself again' }))
  await waitFor(() => expect(screen.queryByRole('region', { name: NAME })).toBeNull())
  expect(sent).toHaveLength(1)
  expect(JSON.stringify(sent[0])).toContain('backup:1')
})

it('stays when something new was found meanwhile', async () => {
  const user = userEvent.setup()
  open(trashHold, { status: 409, body: { detail: { code: 'trash_hold_changed', message: 'x' } } })
  const panel = within(await screen.findByRole('region', { name: NAME }))
  await user.click(panel.getByRole('button', { name: 'The Trash is in order' }))
  await user.click(panel.getByRole('button', { name: 'Yes, empty it by itself again' }))
  expect(await panel.findByRole('alert')).toHaveTextContent('Something new was found')
})
