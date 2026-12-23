import { screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { BackupHealth } from './auth/api'
import { renderApp } from './test/renderApp'
import { mockServer, signedInRoutes } from './test/server'

// The last database backup and its failures, on the owner's storage page.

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

async function panel(backup: BackupHealth) {
  mockServer({
    ...signedInRoutes(),
    'GET /api/admin/storage': { body: storage },
    'GET /api/admin/keys': { body: { status: 'ready', message: 'ok', keyFile: null, kitConfirmedAt: null, challenge: null, backup } },
  })
  renderApp('/admin/storage')
  return within(await screen.findByRole('region', { name: 'Database backup' }))
}

describe('database backups on the storage page', () => {
  it('shows the last good backup', { timeout: 20_000 }, async () => {
    const shown = await panel({ state: 'ok', lastSuccessAt: '2026-12-21T03:00:00Z', problem: null, detail: null, failedAt: null, photosSince: 41 })
    expect(shown.getByText('The database is backed up to the bucket every day, and sooner after larger changes.')).toBeInTheDocument()
    expect(shown.getByText(/^Last good backup: .*2026/)).toBeInTheDocument()
    expect(shown.getByText('41 photos and videos added since the last backup')).toBeInTheDocument()
  })

  it('says why a backup failed, next to the last good one', async () => {
    const detail = 'The database runs PostgreSQL 19. This version of OpenPhotos can back up and restore PostgreSQL 16, 17, 18.'
    const shown = await panel({ state: 'failing', lastSuccessAt: '2026-12-20T03:00:00Z', problem: 'postgres_version_unsupported', detail, failedAt: '2026-12-21T03:00:00Z' })
    expect(shown.getByText(/The last database backup failed/)).toHaveClass('field-error')
    expect(shown.getByText(/Update OpenPhotos/)).toBeInTheDocument()
    expect(shown.getByText(/runs PostgreSQL 19/)).toBeInTheDocument()
    expect(shown.getByText(/^Last good backup: /)).toBeInTheDocument()
    expect(shown.queryByText(/since the last backup/)).toBeNull() // an older server does not say
  })
})
