import type { AuthState } from '../../auth/session'

export type Step = 'token' | 'account' | 'kit' | 'confirm' | 'storage' | 'done'

/** Where setup stands: the step the server's state calls for, and the steps that may be shown now. */
export function stepFor(state: AuthState, hasKit: boolean, hasToken: boolean): { next: Step; allowed: Step[] } | null {
  if (state.status === 'setup') {
    return state.tokenRequired && !hasToken ? { next: 'token', allowed: ['token'] } : { next: 'account', allowed: ['token', 'account'] }
  }
  if (state.status !== 'signed-in' || state.user.role !== 'owner') return null
  // A kit in memory means the server made the key: the state may just not have refreshed yet.
  if (state.keys === 'setup_required') return hasKit ? { next: 'kit', allowed: ['kit', 'confirm'] } : { next: 'kit', allowed: ['kit'] }
  if (state.keys === 'kit_unconfirmed') return hasKit ? { next: 'kit', allowed: ['kit', 'confirm'] } : { next: 'confirm', allowed: ['confirm'] }
  return { next: 'storage', allowed: ['storage', 'done'] }
}

/** Splits `OPK1-AAAAA-BBBBB-...` into its prefix and numbered groups. */
export function kitParts(kit: string): { prefix: string; groups: string[] } {
  const [prefix = '', ...groups] = kit.split('-')
  return { prefix, groups }
}
