import { describe, expect, it } from 'vitest'
import type { Me } from './api'
import { resolveGuard, safeNext, signInUrl } from './guard'
import type { AuthState } from './session'

const user = (role: Me['role']): Me => ({ id: 'u', email: 'a@b.c', displayName: 'A', role, libraryId: 'l', createdAt: '' })
const at = (pathname: string, search = '') => ({ pathname, search })

describe('resolveGuard', () => {
  it('local mode: the library renders; the auth screens do not exist', () => {
    const state: AuthState = { status: 'local' }
    expect(resolveGuard(state, at('/'))).toBeNull()
    expect(resolveGuard(state, at('/albums'))).toBeNull()
    expect(resolveGuard(state, at('/sign-in'))).toBe('/')
    expect(resolveGuard(state, at('/setup/token'))).toBe('/')
    expect(resolveGuard(state, at('/invite/abc'))).toBe('/')
  })

  it('does not redirect while probing, unreachable or in key error', () => {
    for (const status of ['probing', 'unreachable', 'key_error'] as const) {
      expect(resolveGuard({ status } as AuthState, at('/albums'))).toBeNull()
    }
  })

  it('a server in setup mode sends everything to /setup', () => {
    const state: AuthState = { status: 'setup', tokenRequired: true }
    expect(resolveGuard(state, at('/'))).toBe('/setup')
    expect(resolveGuard(state, at('/sign-in'))).toBe('/setup')
    expect(resolveGuard(state, at('/setup/account'))).toBeNull()
  })

  it('signed out: to /sign-in keeping the return URL', () => {
    const state: AuthState = { status: 'signed-out' }
    expect(resolveGuard(state, at('/albums/a1', '?q=sea'))).toBe('/sign-in?next=%2Falbums%2Fa1%3Fq%3Dsea')
    expect(resolveGuard(state, at('/'))).toBe('/sign-in?next=%2F')
    expect(resolveGuard(state, at('/sign-in'))).toBeNull()
    expect(resolveGuard(state, at('/invite/abc'))).toBeNull()
    expect(resolveGuard(state, at('/reset'))).toBeNull()
    expect(resolveGuard(state, at('/forgot-password'))).toBeNull()
    expect(resolveGuard(state, at('/setup/account'))).toBe('/sign-in')
  })

  it('signed in: leaves /sign-in for the return URL, never for another site', () => {
    const state: AuthState = { status: 'signed-in', user: user('member'), keys: 'ready' }
    expect(resolveGuard(state, at('/sign-in', '?next=%2Falbums'))).toBe('/albums')
    expect(resolveGuard(state, at('/sign-in', '?next=https%3A%2F%2Fevil.example'))).toBe('/')
    expect(resolveGuard(state, at('/sign-in', '?next=%2F%2Fevil.example'))).toBe('/')
    expect(resolveGuard(state, at('/sign-in'))).toBe('/')
    expect(resolveGuard(state, at('/albums'))).toBeNull()
  })

  it('members cannot open the setup wizard', () => {
    expect(resolveGuard({ status: 'signed-in', user: user('member'), keys: 'ready' }, at('/setup/kit'))).toBe('/')
  })

  it('an owner whose keys are not set up is held in the wizard', () => {
    const state: AuthState = { status: 'signed-in', user: user('owner'), keys: 'setup_required' }
    expect(resolveGuard(state, at('/'))).toBe('/setup/kit')
    expect(resolveGuard(state, at('/account'))).toBe('/setup/kit')
    expect(resolveGuard(state, at('/setup/kit'))).toBeNull()
    expect(resolveGuard({ ...state, keys: 'ready' }, at('/'))).toBeNull()
  })
})

describe('safeNext', () => {
  it('accepts only in-app paths that are not auth screens', () => {
    expect(safeNext('/albums?x=1')).toBe('/albums?x=1')
    expect(safeNext('//evil.example')).toBeNull()
    expect(safeNext('/\\evil.example')).toBeNull()
    expect(safeNext('https://evil.example')).toBeNull()
    expect(safeNext('/sign-in')).toBeNull()
    expect(safeNext('/forgot-password')).toBeNull()
    expect(safeNext('/setup/kit')).toBeNull()
    expect(safeNext(null)).toBeNull()
    expect(signInUrl('//evil')).toBe('/sign-in')
  })
})
