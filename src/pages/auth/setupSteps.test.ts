import { describe, expect, it } from 'vitest'
import type { Me } from '../../auth/api'
import type { AuthState } from '../../auth/session'
import { kitParts, stepFor } from './setupSteps'

const owner = { id: 'u', email: 'a@b.c', displayName: 'A', role: 'owner', libraryId: 'l', createdAt: '' } as Me
const signedIn = (keys: 'ready' | 'setup_required' | 'kit_unconfirmed'): AuthState => ({ status: 'signed-in', user: owner, keys })

describe('stepFor', () => {
  it('asks for the token first when one is required', () => {
    expect(stepFor({ status: 'setup', tokenRequired: true }, false, false)?.next).toBe('token')
    expect(stepFor({ status: 'setup', tokenRequired: true }, false, true)?.next).toBe('account')
    expect(stepFor({ status: 'setup', tokenRequired: false }, false, false)?.next).toBe('account')
  })

  it('follows the server key state once the owner exists', () => {
    expect(stepFor(signedIn('setup_required'), false, false)).toEqual({ next: 'kit', allowed: ['kit'] })
    // Continue clicked before the state caught up with the kit just made.
    expect(stepFor(signedIn('setup_required'), true, false)).toEqual({ next: 'kit', allowed: ['kit', 'confirm'] })
    expect(stepFor(signedIn('kit_unconfirmed'), true, false)?.allowed).toEqual(['kit', 'confirm'])
    // The kit is gone after a reload: only confirmation (with the key file hint) is possible.
    expect(stepFor(signedIn('kit_unconfirmed'), false, false)).toEqual({ next: 'confirm', allowed: ['confirm'] })
    expect(stepFor(signedIn('ready'), false, false)?.next).toBe('storage')
  })

  it('is not for members or signed-out visitors', () => {
    expect(stepFor({ status: 'signed-out' }, false, false)).toBeNull()
    expect(stepFor({ status: 'signed-in', user: { ...owner, role: 'member' }, keys: 'ready' }, false, false)).toBeNull()
  })
})

describe('kitParts', () => {
  it('splits the prefix from the numbered groups', () => {
    expect(kitParts('OPK1-AAAAA-BBBBB-CCCCC')).toEqual({ prefix: 'OPK1', groups: ['AAAAA', 'BBBBB', 'CCCCC'] })
  })
})
