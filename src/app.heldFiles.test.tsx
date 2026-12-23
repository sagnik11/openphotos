import { screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { HeldFiles } from './auth/api'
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

function open(heldFiles: HeldFiles | null) {
  mockServer({
    ...signedInRoutes(),
    'GET /api/admin/storage': { body: { ...storage, heldFiles } },
    'GET /api/admin/keys': { body: { status: 'ready', message: 'ok', keyFile: null, kitConfirmedAt: null, challenge: null } },
  })
  renderApp('/admin/storage')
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
    expect(shown.getByText(/openphotos recover/)).toBeInTheDocument()
    expect(shown.queryByText(/older copy/)).toBeNull()
  })

  it('come with a warning and the right backup when the database looks like an older copy', async () => {
    const backupId = '019b1111-2222-7333-8444-555555555555'
    open({ ...held, setBack: true, setBackTo: '2026-12-10T03:00:00Z', backupId, backupAt: '2026-12-12T03:00:00Z' })
    const shown = await panel()
    expect(shown.getByText(/looks like an older copy, from about .*2026/)).toHaveClass('field-error')
    expect(shown.getByText(new RegExp(`newest backup from before that is ${backupId}`))).toBeInTheDocument()
  })
})
