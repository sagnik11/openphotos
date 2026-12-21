import { describe, expect, it } from 'vitest'
import { ApiError } from '../api/http'
import type { Me } from './api'
import { bootstrap, type Bootstrap } from './session'

const me = (role: Me['role']): Me => ({ id: 'u', email: 'a@b.c', displayName: 'A', role, libraryId: 'l', createdAt: '' })

const fake = (overrides: Partial<Bootstrap> = {}): Bootstrap => ({
  probe: async () => ({ kind: 'ok' }),
  setupStatus: async () => ({ needsSetup: false, setupTokenRequired: true }),
  session: async () => ({ user: { id: 'u' } }),
  me: async () => me('member'),
  keyStatus: async () => ({ status: 'ready', message: '', keyFile: null, kitConfirmedAt: null, challenge: null }),
  keysReady: async () => true,
  ...overrides,
})

describe('bootstrap', () => {
  it('no server: local mode, and nothing else is asked', async () => {
    const asked: string[] = []
    const state = await bootstrap(
      fake({
        probe: async () => ({ kind: 'none' }),
        setupStatus: async () => (asked.push('setup'), { needsSetup: false, setupTokenRequired: false }),
        session: async () => (asked.push('session'), null),
      }),
    )
    expect(state).toEqual({ status: 'local' })
    expect(asked).toEqual([])
  })

  it('a server refusing to run is its own state', async () => {
    expect(await bootstrap(fake({ probe: async () => ({ kind: 'key_error', message: 'key missing' }) }))).toEqual({ status: 'key_error', message: 'key missing' })
  })

  it('first run: setup mode, with whether a token is needed', async () => {
    expect(await bootstrap(fake({ setupStatus: async () => ({ needsSetup: true, setupTokenRequired: false }) }))).toEqual({ status: 'setup', tokenRequired: false })
  })

  it('no session: signed out', async () => {
    expect(await bootstrap(fake({ session: async () => null }))).toEqual({ status: 'signed-out' })
  })

  it('a session that /api/me refuses is an expired one', async () => {
    const state = await bootstrap(fake({ me: async () => Promise.reject(new ApiError({ status: 401, code: 'unauthenticated' })) }))
    expect(state).toEqual({ status: 'signed-out', notice: 'expired' })
  })

  it('a member with keys not ready waits for the owner', async () => {
    const state = await bootstrap(fake({ keysReady: async () => Promise.reject(new ApiError({ status: 409, code: 'setup_incomplete' })) }))
    expect(state).toMatchObject({ status: 'signed-in', keys: 'owner_pending' })
  })

  it('an owner learns the key state from /api/admin/keys', async () => {
    const owner = fake({
      me: async () => me('owner'),
      keyStatus: async () => ({ status: 'kit_unconfirmed', message: '', keyFile: '/keys/k', kitConfirmedAt: null, challenge: null }),
    })
    expect(await bootstrap(owner)).toMatchObject({ status: 'signed-in', keys: 'kit_unconfirmed', keyFile: '/keys/k' })
    expect(await bootstrap({ ...owner, keyStatus: async () => ({ status: 'setup_required', message: '', keyFile: null, kitConfirmedAt: null, challenge: null }) })).toMatchObject({
      keys: 'setup_required',
    })
    expect(await bootstrap(fake({ me: async () => me('owner') }))).toMatchObject({ keys: 'ready' })
  })

  it('an owner session too old for key status must sign in again', async () => {
    const state = await bootstrap(
      fake({ me: async () => me('owner'), keyStatus: async () => Promise.reject(new ApiError({ status: 403, code: 'reauth_required' })) }),
    )
    expect(state).toEqual({ status: 'signed-out', notice: 'reauth' })
  })

  it('a server that cannot be reached offers a retry', async () => {
    expect(await bootstrap(fake({ setupStatus: async () => Promise.reject(new ApiError({ status: 0 })) }))).toEqual({ status: 'unreachable' })
    expect((await bootstrap(fake({ me: async () => Promise.reject(new ApiError({ status: 503 })) }))).status).toBe('unreachable')
  })
})
