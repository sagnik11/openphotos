/**
 * The route guard as a pure function: given the session state and the URL, where must the browser go instead?
 * `null` means "render this route". The component that applies it is `AuthGate` (src/auth/AuthGate.tsx).
 */
import type { AuthState } from './session'

export const SIGN_IN_PATH = '/sign-in'
export const SETUP_PATH = '/setup'
export const FORGOT_PATH = '/forgot-password'

export const isSetupPath = (pathname: string) => pathname === SETUP_PATH || pathname.startsWith(`${SETUP_PATH}/`)
/** Routes reachable without a session: sign-in, asking for a new password and the link pages (invite, reset). */
export const isPublicAuthPath = (pathname: string) =>
  pathname === SIGN_IN_PATH || pathname === FORGOT_PATH || pathname === '/invite' || pathname.startsWith('/invite/') || pathname === '/reset' || pathname.startsWith('/reset/')

/** A return URL is accepted only when it is a path in this app (no scheme, no `//host`, not an auth page). */
export function safeNext(value: string | null | undefined): string | null {
  if (!value || !value.startsWith('/') || value.startsWith('//') || value.startsWith('/\\')) return null
  const path = value.split(/[?#]/)[0]!
  if (path === SIGN_IN_PATH || isSetupPath(path) || isPublicAuthPath(path)) return null
  return value
}

export const signInUrl = (next: string) => {
  const safe = safeNext(next)
  return safe ? `${SIGN_IN_PATH}?next=${encodeURIComponent(safe)}` : SIGN_IN_PATH
}

export function resolveGuard(state: AuthState, location: { pathname: string; search: string; hash?: string }): string | null {
  const { pathname, search } = location
  const setup = isSetupPath(pathname)
  const publicAuth = isPublicAuthPath(pathname)
  switch (state.status) {
    case 'local':
      // No server, no accounts: the auth screens do not exist here.
      return setup || publicAuth ? '/' : null
    case 'probing':
    case 'unreachable':
    case 'key_error':
      return null
    case 'setup':
      return setup ? null : SETUP_PATH
    case 'signed-out':
      if (setup) return SIGN_IN_PATH
      if (publicAuth) return null
      return signInUrl(pathname + search)
    case 'signed-in': {
      if (pathname === SIGN_IN_PATH) return safeNext(new URLSearchParams(search).get('next')) ?? '/'
      if (state.user.role !== 'owner') return setup ? '/' : null
      // An owner whose keys are not ready is held in the wizard until the recovery kit is confirmed.
      if (state.keys !== 'ready' && !setup && !publicAuth) return `${SETUP_PATH}/kit`
      return null
    }
  }
}
