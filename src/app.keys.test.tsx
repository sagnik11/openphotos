import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { KeyStatus, ProcessKeys } from './auth/api'
import { externalStep } from './pages/admin/rotationSteps'
import { renderApp } from './test/renderApp'
import { member, mockServer, signedInRoutes } from './test/server'

// The owner's keys: checking the recovery kit, changing the master key (a file, or a secret of the platform), and the
// repair after an older copy of the database was restored.

const OLD = '1111111111111111'
const NEW = '2222222222222222'
const KIT = `OPK1-${Array.from({ length: 12 }, (_, i) => String.fromCharCode(65 + i).repeat(5)).join('-')}`

const has = (keyId: string, nextKeyId: string | null = null): ProcessKeys => ({ keyId, nextKeyId, nextProblem: null, seenAt: null })
const ready: KeyStatus = {
  status: 'ready',
  message: 'ok',
  masterKeyId: OLD,
  keyFile: '/run/openphotos/keys/master.key',
  keySource: 'file',
  kitConfirmedAt: '2026-12-01T10:00:00Z',
  kitReminderDue: false,
  challenge: null,
  rotation: null,
  externalKeys: null,
  previousKeyFilePresent: false,
}
const secret: KeyStatus = { ...ready, keyFile: null, keySource: 'environment', externalKeys: { api: has(OLD), worker: null } }
const challenge = { purpose: 'rotation' as const, groups: [3, 9] }
const issued = { masterKeyId: NEW, instanceId: 'i1', keyFile: null, challenge, warning: 'Keep it private.' }

const type = async (first: string, second: string) => {
  await userEvent.type(screen.getByLabelText('Group 3'), first)
  await userEvent.type(screen.getByLabelText('Group 9'), second)
}
const panel = (name: string) => screen.findByRole('region', { name })

beforeEach(() => {
  vi.stubGlobal('URL', Object.assign(URL, { createObjectURL: () => 'blob:kit', revokeObjectURL: () => {} }))
})

describe('the keys page', () => {
  it('is for the owner only', async () => {
    mockServer(signedInRoutes(member))
    renderApp('/admin/keys')
    expect(await screen.findByText('Page not found')).toBeInTheDocument()
  })

  it('starts nothing by itself, and says what a rotation does not do', async () => {
    const server = mockServer({ ...signedInRoutes(), 'GET /api/admin/keys': { body: ready } })
    renderApp('/admin/keys')
    const copied = await panel('Someone may have copied my key')
    expect(within(copied).getByText(/system key\) is not replaced either/)).toBeInTheDocument()
    expect(within(copied).getByText(/does not undo what has happened/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Rotate the master key…' }))
    expect(screen.getByText(/Nothing changes until you have typed two groups/)).toBeInTheDocument()
    expect(server.calls.filter((c) => c.method !== 'GET')).toEqual([])
  })

  it('checks the kit when it is time', { timeout: 20_000 }, async () => {
    let status = { ...ready, kitReminderDue: true }
    const server = mockServer({
      ...signedInRoutes(),
      'GET /api/admin/keys': () => ({ body: status }),
      'POST /api/admin/keys/challenge': { body: { purpose: 'reminder', groups: [3, 9] } },
      'POST /api/admin/keys/confirm': () => ({ body: (status = { ...status, kitReminderDue: false }) }),
    })
    renderApp('/admin/keys')
    expect(await screen.findByText(/It is time to check your recovery kit/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Check my kit' }))
    await screen.findByLabelText('Group 3')
    await type('ccccc', 'iiiii')
    await userEvent.click(screen.getByRole('button', { name: 'Check kit' }))
    expect(await screen.findByText('Your recovery kit is the right one.')).toBeInTheDocument()
    expect(server.find('POST', '/api/admin/keys/confirm')[0]?.body).toEqual({ groups: ['CCCCC', 'IIIII'] })
    expect(screen.queryByText(/It is time to check/)).toBeNull()
  })
})

describe('changing a master key that is a file', () => {
  it('shows the new kit once, and uses it only after two of its groups', { timeout: 30_000 }, async () => {
    let status: KeyStatus = ready
    const server = mockServer({
      ...signedInRoutes(),
      'GET /api/admin/keys': () => ({ body: status }),
      'POST /api/admin/keys/rotation': () => {
        status = { ...ready, rotation: 'prepared', challenge }
        return { status: 201, body: { ...issued, kit: KIT } }
      },
      'POST /api/admin/keys/rotation/confirm': () => ({ body: (status = { ...ready, masterKeyId: NEW, previousKeyFilePresent: true }) }),
      'POST /api/admin/keys/rotation/cleanup': () => ({ body: (status = { ...status, previousKeyFilePresent: false }) }),
    })
    renderApp('/admin/keys')
    await userEvent.click(await screen.findByRole('button', { name: 'Rotate the master key…' }))
    await userEvent.click(screen.getByRole('button', { name: 'Create the new kit' }))
    const sheet = await screen.findByRole('region', { name: 'Recovery kit' })
    expect(within(sheet).getByText('CCCCC')).toBeInTheDocument()
    // No kit check of the old key meanwhile, and no way on before the kit is saved.
    expect(screen.queryByRole('button', { name: 'Check my kit' })).toBeNull()
    expect(screen.queryByLabelText('Group 3')).toBeNull()
    await userEvent.click(screen.getByLabelText('I have saved my recovery kit in a safe place.'))
    await type('CCCCC', 'IIIII')
    await userEvent.click(screen.getByRole('button', { name: 'Use the new key' }))
    expect(await screen.findByText(/The rotation is finished/)).toBeInTheDocument()
    expect(screen.queryByText('CCCCC')).toBeNull()
    expect(server.find('POST', '/api/admin/keys/rotation/confirm')[0]?.body).toEqual({ groups: ['CCCCC', 'IIIII'] })
    await userEvent.click(screen.getByRole('button', { name: 'Delete the old key file' }))
    expect(await screen.findByText('The old key file was deleted.')).toBeInTheDocument()
  })

  it('after a reload the kit is gone: confirm it if it was saved, or cancel', { timeout: 20_000 }, async () => {
    let status: KeyStatus = { ...ready, rotation: 'prepared', challenge }
    const server = mockServer({
      ...signedInRoutes(),
      'GET /api/admin/keys': () => ({ body: status }),
      'DELETE /api/admin/keys/rotation': () => {
        status = ready
        return { status: 204 }
      },
    })
    renderApp('/admin/keys')
    expect(await screen.findByText(/it cannot be shown again/)).toBeInTheDocument()
    expect(screen.getByLabelText('Group 3')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Cancel the rotation' }))
    expect(await screen.findByText(/The rotation was cancelled/)).toBeInTheDocument()
    expect(server.find('DELETE', '/api/admin/keys/rotation')).toHaveLength(1)
  })
})

describe('changing a master key that is a secret', () => {
  it('follows the owner from step to step', { timeout: 40_000 }, async () => {
    let status: KeyStatus = secret
    const server = mockServer({
      ...signedInRoutes(),
      'GET /api/admin/keys': () => ({ body: status }),
      'POST /api/admin/keys/rotation': () => {
        status = { ...status, rotation: 'prepared', challenge }
        return { status: 201, body: { ...issued, kit: null, external: true } }
      },
      'POST /api/admin/keys/rotation/confirm': () => ({ body: (status = { ...status, rotation: 'committed', challenge: null, masterKeyId: NEW }) }),
      'POST /api/admin/keys/rotation/finish': () => ({ body: (status = { ...status, rotation: null }) }),
    })
    renderApp('/admin/keys')
    const steps = within(await panel('Rotate the master key'))
    const current = () => steps.getAllByRole('listitem').find((li) => li.getAttribute('aria-current') === 'step')
    const again = () => userEvent.click(steps.getByRole('button', { name: 'Check again' }))
    expect(current()).toHaveTextContent('1. Make the new key')
    expect(steps.getByText(/openphotos keys init$/)).toBeInTheDocument()

    // The API restarted with the second secret, the worker not yet.
    status = { ...secret, externalKeys: { api: has(OLD, NEW), worker: null } }
    await again()
    await waitFor(() => expect(current()).toHaveTextContent('3. Confirm the new kit'))
    expect(steps.getByText(NEW)).toBeInTheDocument()
    expect(steps.getByText(/The worker has not started with the new secret yet/)).toBeInTheDocument()
    status = { ...secret, externalKeys: { api: has(OLD, NEW), worker: has(OLD, NEW) } }
    await again()
    await waitFor(() => expect(steps.queryByText(/The worker has not started/)).toBeNull())

    await userEvent.click(steps.getByRole('button', { name: 'It is the same ID' }))
    await screen.findByLabelText('Group 3')
    await type('CCCCC', 'IIIII')
    await userEvent.click(steps.getByRole('button', { name: 'Use the new key' }))
    await waitFor(() => expect(current()).toHaveTextContent('4. Make it the main secret'))
    expect(screen.getByText(/keep both kits/)).toBeInTheDocument()
    expect(steps.queryByRole('button', { name: 'Finish' })).toBeNull()

    status = { ...status, externalKeys: { api: has(NEW), worker: has(NEW) } }
    await again()
    await waitFor(() => expect(current()).toHaveTextContent('5. Finish'))
    const finish = steps.getByRole('button', { name: 'Finish' })
    expect(finish).toBeDisabled()
    await userEvent.click(steps.getByLabelText(/I have the new recovery kit/))
    await userEvent.click(finish)
    expect(await screen.findByText(/Only the new recovery kit works now/)).toBeInTheDocument()
    expect(server.find('POST', '/api/admin/keys/rotation/finish')).toHaveLength(1)
  })

  it('says in words why the server refused', async () => {
    mockServer({
      ...signedInRoutes(),
      'GET /api/admin/keys': { body: { ...secret, rotation: 'committed', masterKeyId: NEW, externalKeys: { api: has(NEW), worker: has(NEW) } } },
      'POST /api/admin/keys/rotation/finish': { status: 409, body: { detail: { code: 'worker_key_old', message: 'x' } } },
    })
    renderApp('/admin/keys')
    await userEvent.click(await screen.findByLabelText(/I have the new recovery kit/))
    await userEvent.click(screen.getByRole('button', { name: 'Finish' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('The worker has not started with the new secret yet')
  })

  it('works out the step from what the processes were started with', () => {
    const at = (rotation: KeyStatus['rotation'], masterKeyId: string, api: ProcessKeys, worker: ProcessKeys | null) =>
      externalStep({ ...secret, rotation, masterKeyId, externalKeys: { api, worker } })
    expect(at(null, OLD, has(OLD, OLD), null)).toEqual({ step: 1, workerWaits: false, sameKey: true })
    expect(at('prepared', OLD, has(OLD, NEW), has(OLD, NEW)).step).toBe(3)
    for (const [api, worker] of [
      [has(OLD, NEW), has(OLD, NEW)],
      [has(NEW, OLD), has(NEW)],
      [has(NEW), has(NEW, OLD)],
      [has(NEW), has(OLD, NEW)],
      [has(NEW), null],
      [has(NEW), { ...has(NEW), nextProblem: 'damaged' }],
    ] as const) {
      expect(at('committed', NEW, api, worker).step).toBe(4)
    }
    expect(at('committed', NEW, has(NEW), has(NEW)).step).toBe(5)
  })
})

describe('repair on the key error page', () => {
  const broken = (code: string) => ({ status: 503, body: { status: 'key_error', version: 'test', code, message: `This key (${NEW}) is not the key this instance uses (${OLD}).` } })

  it('lets the owner sign in and read the keys back from the bucket', { timeout: 40_000 }, async () => {
    let signedIn = false
    let repaired = false
    const healthy = signedInRoutes()
    const server = mockServer({
      ...healthy,
      'GET /api/health': () => (repaired ? { body: { status: 'ok', version: 'test' } } : broken('master_key_mismatch')),
      'POST /api/auth/sign-in/email': () => {
        signedIn = true
        return { body: { redirect: false, token: 't1', user: { id: 'u1', email: 'owner@example.com', name: 'Olive' } } }
      },
      'GET /api/admin/keys/repair': () =>
        signedIn
          ? { body: { databaseKeyId: OLD, provider: 's3', bucket: 'photos', endpoint: null, needsCredentials: true } }
          : { status: 401, body: { detail: { code: 'unauthorized', message: 'x' } } },
      'POST /api/admin/keys/repair': () => {
        repaired = true
        return { body: { status: 'ready', message: 'ok', masterKeyId: NEW } }
      },
    })
    renderApp('/')
    expect(await screen.findByText(new RegExp(NEW))).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Repair from the bucket' }))
    await userEvent.type(await screen.findByLabelText('Email'), 'owner@example.com')
    await userEvent.type(screen.getByLabelText('Password'), 'correct horse battery')
    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }))
    await userEvent.type(await screen.findByLabelText('Access key ID'), 'AKIDEXAMPLE')
    await userEvent.type(screen.getByLabelText('Secret access key'), 'example-secret')
    await userEvent.click(screen.getByRole('button', { name: 'Repair the keys' }))
    await waitFor(() => expect(screen.queryByText('The server needs attention')).toBeNull())
    expect(server.find('POST', '/api/admin/keys/repair')[0]?.body).toEqual({ credentials: { accessKeyId: 'AKIDEXAMPLE', secretAccessKey: 'example-secret' } })
  })

  it('is not offered for any other key problem', async () => {
    mockServer({ ...signedInRoutes(), 'GET /api/health': broken('master_key_missing') })
    renderApp('/')
    expect(await screen.findByText('The server needs attention')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Repair from the bucket' })).toBeNull()
  })
})
