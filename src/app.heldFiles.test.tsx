import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import type { BringBack, HeldFiles } from './auth/api'
import { hasHeldNews } from './pages/admin/heldNews'
import { renderApp } from './test/renderApp'
import { mockServer, signedInRoutes } from './test/server'

// Originals in the bucket that the database does not know, on the owner's storage page. They are never deleted.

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
const held: HeldFiles = {
  checkedAt: '2026-12-22T03:00:00Z',
  count: 42,
  bytes: 3_000_000,
  firstAt: '2026-12-10T10:00:00Z',
  lastAt: '2026-12-12T10:00:00Z',
  setBack: false,
  setBackTo: null,
  backupId: null,
  backupAt: null,
}

const run: BringBack = {
  state: 'running',
  startedAt: '2026-12-23T09:00:00Z',
  finishedAt: null,
  found: 42,
  foundBytes: 4_000_000,
  handled: 21,
  handledBytes: 1_000_000,
  added: 20,
  duplicate: 1,
  damaged: 0,
  unknownLibrary: 0,
  unknownKey: 0,
  unknownType: 0,
}

function open(heldFiles: HeldFiles | null, bringBack: BringBack | null = null) {
  let current = bringBack
  const server = mockServer({
    ...signedInRoutes(),
    'GET /api/admin/storage': () => ({ body: { ...storage, heldFiles, bringBack: current } }),
    'POST /api/admin/storage/bring-back': () => {
      current = { ...run, found: 0, foundBytes: 0, handled: 0, handledBytes: 0, added: 0, duplicate: 0 }
      return { status: 202, body: current }
    },
    'GET /api/admin/keys': { body: { status: 'ready', message: 'ok', keyFile: null, kitConfirmedAt: null, challenge: null } },
  })
  renderApp('/admin/storage')
  return server
}
const panel = async () => within(await screen.findByRole('region', { name: 'Files without a photo' }))

describe('files the database does not know', () => {
  it('are not mentioned when there are none', { timeout: 20_000 }, async () => {
    open(null)
    expect(await screen.findByRole('region', { name: 'Connected bucket' })).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: 'Files without a photo' })).toBeNull()
  })

  it('are counted, with why they stay and how to get them back', async () => {
    open(held)
    const shown = await panel()
    expect(shown.getByText(/The bucket has 42 originals \(.*\) that the database does not know/)).toBeInTheDocument()
    expect(shown.getByText(/OpenPhotos never deletes them/)).toBeInTheDocument()
    expect(shown.getByText(/Their names, albums, favorites, captions and corrected dates do not come back/)).toBeInTheDocument()
    expect(shown.queryByText(/The better way/)).toBeNull()
    expect(shown.queryByText(/older copy/)).toBeNull()
  })

  it('come with a warning, and with the backup as the better way, when the database looks like an older copy', async () => {
    const backupId = '019b1111-2222-7333-8444-555555555555'
    open({ ...held, setBack: true, setBackTo: '2026-12-10T03:00:00Z', backupId, backupAt: '2026-12-12T03:00:00Z' })
    const shown = await panel()
    expect(shown.getByText(/looks like an older copy, from about .*2026/)).toHaveClass('field-error')
    expect(shown.getByText(/There is a backup from .*2026/)).toBeInTheDocument()
    expect(shown.getByText(new RegExp(`The backup is ${backupId}`))).toBeInTheDocument()
    expect(shown.getAllByRole('heading', { level: 3 }).map((h) => h.textContent)).toEqual([
      'The better way: with names, albums and favorites',
      'The simple way: only the photos',
    ])
  })

  it('come back after a second question', async () => {
    const user = userEvent.setup()
    const server = open(held)
    const shown = await panel()
    await user.click(shown.getByRole('button', { name: 'Bring them back' }))
    expect(shown.getByText(/Nothing in the bucket is changed or deleted/)).toBeInTheDocument()
    expect(server.find('POST', '/api/admin/storage/bring-back')).toHaveLength(0)
    await user.click(shown.getByRole('button', { name: 'Yes, bring them back' }))
    await waitFor(() => expect(shown.getByText('Looking for the files…')).toBeInTheDocument())
    expect(server.find('POST', '/api/admin/storage/bring-back')).toHaveLength(1)
    expect(shown.queryByRole('button')).toBeNull()
  })

  it('show how far it is, by size', async () => {
    open(held, run)
    const shown = await panel()
    expect(shown.getByText(/21 of 42 files/)).toBeInTheDocument()
    expect(shown.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '25')
    expect(shown.queryByRole('button')).toBeNull()
  })

  it('say when it stopped, and go on from there without another question', async () => {
    const user = userEvent.setup()
    const server = open(held, { ...run, state: 'stopped' })
    const shown = await panel()
    expect(shown.getByText(/stopped after 21 of 42 files/)).toHaveClass('field-error')
    await user.click(shown.getByRole('button', { name: 'Go on where it stopped' }))
    await waitFor(() => expect(server.find('POST', '/api/admin/storage/bring-back')).toHaveLength(1))
  })

  it('are listed by reason when some could not come back', async () => {
    const done: BringBack = { ...run, state: 'done', finishedAt: '2026-12-23T10:00:00Z', handled: 42, added: 38, duplicate: 1, unknownKey: 3 }
    open({ ...held, count: 4 }, done)
    const shown = await panel()
    expect(shown.getByText(/38 photos came back/)).toBeInTheDocument()
    expect(shown.getByText(/the album “Recovered on 2026-12-23”/)).toBeInTheDocument()
    expect(shown.getAllByRole('listitem').map((item) => item.textContent)).toEqual([
      expect.stringMatching(/^1 is a second copy/),
      expect.stringMatching(/^3 need a key this server does not have/),
    ])
  })

  it('are not offered again when only second copies and damaged files are left', async () => {
    open({ ...held, count: 4 }, { ...run, state: 'done', finishedAt: '2026-12-23T10:00:00Z', handled: 42, added: 38, duplicate: 1, damaged: 3 })
    const shown = await panel()
    expect(shown.getAllByRole('listitem')).toHaveLength(2)
    expect(shown.queryByRole('button')).toBeNull()
  })

  it('leave the result on the page for a week when nothing is left', () => {
    const ended = (days: number): BringBack => ({ ...run, state: 'done', finishedAt: new Date(Date.now() - days * 86_400_000).toISOString() })
    expect(hasHeldNews(null, ended(6))).toBe(true)
    expect(hasHeldNews(null, ended(8))).toBe(false)
    expect(hasHeldNews(held, ended(8))).toBe(true)
    expect(hasHeldNews(null, null)).toBe(false)
  })
})
