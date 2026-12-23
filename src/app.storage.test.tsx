import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { file, fileInput } from './test/helpers'
import { member, mockServer, owner, signedInRoutes } from './test/server'
import { renderApp, where } from './test/renderApp'

afterEach(() => {
  vi.restoreAllMocks()
})

const library = (storage: string) => ({ body: { assets: 0, favorites: 0, albums: 0, syncToken: '0', storage } })
const NO_BUCKET = { configured: false, source: 'none', managedByEnvironment: false, locked: false, credentials: { stored: false, hint: null }, report: null }

describe('a server without a bucket', () => {
  it('says so in the empty library, with the way out for the owner', { timeout: 20_000 }, async () => {
    mockServer({ ...signedInRoutes(owner), 'GET /api/library': library('not_connected'), 'GET /api/admin/storage': { body: NO_BUCKET } })
    renderApp('/')
    expect(await screen.findByRole('heading', { name: 'No bucket is connected' })).toBeInTheDocument()
    expect(screen.queryByText('Your library is quiet')).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('link', { name: 'Connect a bucket' }))
    await waitFor(() => expect(where().pathname).toBe('/admin/storage'))
    expect(await screen.findByLabelText('Bucket name')).toBeInTheDocument()
  })

  it('tells everyone else to ask the owner', async () => {
    mockServer({ ...signedInRoutes(member), 'GET /api/library': library('not_connected') })
    renderApp('/')
    expect(await screen.findByText('Photos cannot be added yet. Ask the owner of this server to connect a bucket.')).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Connect a bucket' })).not.toBeInTheDocument()
  })

  it('does not call a bucket that cannot be opened a missing one', async () => {
    mockServer({ ...signedInRoutes(owner), 'GET /api/library': library('unreadable') })
    renderApp('/')
    expect(await screen.findByRole('heading', { name: 'The bucket cannot be opened' })).toBeInTheDocument()
    expect(screen.queryByText('No bucket is connected')).not.toBeInTheDocument()
  })

  it('keeps chosen files waiting and says why, without sending anything', async () => {
    const server = mockServer({ ...signedInRoutes(owner), 'GET /api/library': library('not_connected') })
    renderApp('/')
    await screen.findByRole('heading', { name: 'No bucket is connected' })
    fireEvent.change(fileInput(), { target: { files: [file('beach.heic', 'image/heic')] } })
    const panel = await screen.findByRole('region', { name: 'Uploads are waiting for a bucket' })
    expect(within(panel).getByText('Waiting for a bucket')).toBeInTheDocument()
    expect(within(panel).getByRole('link', { name: 'Connect a bucket' })).toBeInTheDocument()
    expect(server.calls.filter((c) => c.path.startsWith('/api/uploads') && c.method !== 'GET')).toEqual([])

    // The bucket is connected elsewhere: coming back to the tab is enough. (The queue going on is covered by the engine's
    // tests and e2e/start.spec.ts; jsdom cannot hash the file.)
    await userEvent.click(within(panel).getByRole('button', { name: 'Cancel all' }))
    server.routes['GET /api/library'] = library('connected')
    act(() => void document.dispatchEvent(new Event('visibilitychange')))
    expect(await screen.findByText('Your library is quiet')).toBeInTheDocument()
  })
})

describe('where the server runs', () => {
  const STORED = { ...NO_BUCKET, configured: true, source: 'database', provider: 's3', bucket: 'photos' }

  it('is told with the bucket, with the time the database takes', async () => {
    const distance = { location: 'iad01', region: 'ENAM', country: 'US', databaseMs: 2.1, bucketMs: 31 }
    mockServer({ ...signedInRoutes(owner), 'GET /api/admin/storage': { body: STORED }, 'GET /api/admin/storage/distance': { body: distance } })
    renderApp('/admin/storage')
    expect(await screen.findByText('iad01, ENAM, US')).toBeInTheDocument()
    expect(screen.getByText('Database 2.1 ms, bucket 31 ms')).toBeInTheDocument()
  })

  it('is left out where nobody knows, and never in the way', async () => {
    const distance = { location: null, region: null, country: null, databaseMs: 1, bucketMs: null }
    const server = mockServer({ ...signedInRoutes(owner), 'GET /api/admin/storage': { body: STORED }, 'GET /api/admin/storage/distance': { body: distance } })
    renderApp('/admin/storage')
    expect(await screen.findByText('Database 1 ms')).toBeInTheDocument()
    expect(screen.queryByText('Server runs in')).not.toBeInTheDocument()
    cleanup()
    server.routes['GET /api/admin/storage/distance'] = { status: 500, body: { code: 'internal', message: 'No.' } }
    renderApp('/admin/storage')
    expect(await screen.findByText('photos')).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })
})

describe('setup without a bucket', () => {
  it('says what skipping means, and that a bucket is missing at the end', async () => {
    mockServer({ ...signedInRoutes(owner), 'GET /api/admin/storage': { body: NO_BUCKET } })
    renderApp('/setup/storage')
    expect(await screen.findByRole('link', { name: 'Skip for now' })).toHaveAccessibleDescription(/nobody can add photos/)
    await userEvent.click(screen.getByRole('link', { name: 'Skip for now' }))
    expect(await screen.findByRole('heading', { name: 'One thing is missing: a bucket' })).toHaveFocus()
    expect(screen.queryByText(/You can add photos now/)).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Connect a bucket' })).toHaveAttribute('href', '/setup/storage')
  })
})
