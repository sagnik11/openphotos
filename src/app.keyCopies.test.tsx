import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import type { BucketKeys } from './auth/api'
import { renderApp } from './test/renderApp'
import { mockServer, signedInRoutes } from './test/server'

// Whether the bucket holds a copy of every encryption key, on the owner's storage page.

const storage = {
  configured: true,
  source: 'database',
  provider: 's3',
  bucket: 'photos',
  prefix: '',
  region: 'eu-west-1',
  endpoint: null,
  pathStyle: false,
  credentials: { stored: true, kind: 'access_key', hint: 'AB12' },
  locked: true,
  lastCheckAt: null,
  report: null,
}

function serve(copies: () => BucketKeys | undefined) {
  return mockServer({
    ...signedInRoutes(),
    'GET /api/admin/storage': { body: storage },
    'POST /api/admin/storage/recheck': { body: { canSave: true, status: 'ok', results: [] } },
    'GET /api/admin/keys': () => ({ body: { status: 'ready', message: 'ok', keyFile: null, kitConfirmedAt: null, challenge: null, bucketKeys: copies() } }),
  })
}

describe('key copies on the storage page', () => {
  it('warns about missing copies, and Recheck updates it', { timeout: 20_000 }, async () => {
    let copies: BucketKeys = { state: 'missing', missing: 2, checkedAt: '2026-12-21T10:00:00Z', problem: 'envelope_conflict' }
    serve(() => copies)
    renderApp('/admin/storage')
    const panel = await screen.findByRole('region', { name: 'Encryption keys' })
    expect(within(panel).getByText(/2 encryption keys have no confirmed copy in the bucket/)).toBeInTheDocument()
    expect(within(panel).getByText(/holds a different version of one of your encryption keys/)).toBeInTheDocument()
    copies = { state: 'ok', missing: 0, checkedAt: '2026-12-21T10:01:00Z', problem: null }
    await userEvent.click(screen.getByRole('button', { name: 'Recheck' }))
    await waitFor(() => expect(within(panel).getByText('The bucket has a copy of every encryption key.')).toBeInTheDocument())
  })

  it('shows nothing for a server that does not report it', async () => {
    serve(() => undefined)
    renderApp('/admin/storage')
    await screen.findByText('photos')
    expect(screen.queryByRole('region', { name: 'Encryption keys' })).toBeNull()
  })
})
