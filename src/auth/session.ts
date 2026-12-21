/**
 * Session bootstrap and state. On load the client finds out, in order:
 *
 *   1. Is there a server?                     GET /api/health            none -> local mode (no sign-in, as before)
 *   2. Is it in first-run setup?              GET /api/auth/setup/status needsSetup -> /setup
 *   3. Is someone signed in?                  GET /api/auth/get-session  null -> /sign-in
 *   4. Who, and is the library usable?        GET /api/me, then keys:
 *        owner:  GET /api/admin/keys  (not "ready" -> the wizard's key step)
 *        others: GET /api/uploads     (409 setup_incomplete -> "the owner is finishing setup")
 *
 * The route guard (`resolveGuard`) turns that state into redirects; `AuthGate` renders it.
 */
import { createContext, useContext } from 'react'
import { ApiError } from '../api/http'
import { probeServer } from '../upload/api'
import { fetchKeyStatus, fetchMe, fetchSetupStatus, probeKeysReady, type KeySource, type Me } from './api'

/** Where the library stands for the signed-in user. */
export type KeysState = 'ready' | 'setup_required' | 'kit_unconfirmed' | 'owner_pending'

export type AuthState =
  /** Checking for a server. Renders like local mode, unless this browser has seen a server before. */
  | { status: 'probing' }
  /** No server behind this page: the browser-only library, no sign-in. */
  | { status: 'local' }
  | { status: 'unreachable'; message?: string }
  | { status: 'key_error'; message?: string }
  | { status: 'setup'; tokenRequired: boolean }
  | { status: 'signed-out'; notice?: 'expired' | 'reauth' }
  | {
      status: 'signed-in'
      user: Me
      keys: KeysState
      keyFile?: string | null
      /** `environment`: the master key is managed outside OpenPhotos (external key mode). */
      keySource?: KeySource | null
      masterKeyId?: string | null
    }

export type AuthValue = {
  state: AuthState
  /** Runs the bootstrap again (after sign-in, setup, a retry). Resolves with the new state. */
  refresh: () => Promise<AuthState>
  signOut: () => Promise<void>
  /** Ends the local view of the session and asks for a new sign-in (a request needed a fresher session). */
  requireReauth: () => void
}

export const AuthContext = createContext<AuthValue | null>(null)

/** Remembers that this browser has seen a server, so the next load waits instead of flashing the local library. */
export const SERVER_HINT_KEY = 'openphotos.server'

export const setHint = (on: boolean) => {
  try {
    if (on) localStorage.setItem(SERVER_HINT_KEY, '1')
    else localStorage.removeItem(SERVER_HINT_KEY)
  } catch {
    // Storage may be blocked; the hint is only a nicety.
  }
}

export type Bootstrap = {
  probe: typeof probeServer
  setupStatus: typeof fetchSetupStatus
  session: () => Promise<{ user: { id: string } } | null>
  me: typeof fetchMe
  keyStatus: typeof fetchKeyStatus
  keysReady: typeof probeKeysReady
}

export const defaultBootstrap: Bootstrap = {
  probe: probeServer,
  setupStatus: fetchSetupStatus,
  // The Better Auth client is loaded only once a server answered, so local mode does not download it.
  session: async () => {
    const { authClient, callAuth } = await import('./client')
    return callAuth((fetchOptions) => authClient.getSession({ fetchOptions }), { sessionCall: false })
  },
  me: fetchMe,
  keyStatus: fetchKeyStatus,
  keysReady: probeKeysReady,
}

const SERVER_DOWN = (error: unknown) => error instanceof ApiError && (error.network || error.status >= 500)

/** Works out the state described at the top of this file. */
export async function bootstrap(deps: Bootstrap = defaultBootstrap): Promise<AuthState> {
  const probe = await deps.probe()
  if (probe.kind === 'none') return { status: 'local' }
  if (probe.kind === 'key_error') return { status: 'key_error', message: probe.message }
  try {
    const setup = await deps.setupStatus()
    if (setup.needsSetup) return { status: 'setup', tokenRequired: setup.setupTokenRequired }
    if (!(await deps.session())) return { status: 'signed-out' }
    let user: Me
    try {
      user = await deps.me()
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) return { status: 'signed-out', notice: 'expired' }
      throw error
    }
    if (user.role !== 'owner') {
      try {
        await deps.keysReady()
      } catch (error) {
        if (error instanceof ApiError && error.status === 409 && error.code === 'setup_incomplete') {
          return { status: 'signed-in', user, keys: 'owner_pending' }
        }
        // Any other answer (404, 503, ...) is not about key setup; the screens report it themselves.
      }
      return { status: 'signed-in', user, keys: 'ready' }
    }
    try {
      const keys = await deps.keyStatus()
      if (keys.status === 'setup_required' || keys.status === 'kit_unconfirmed') {
        return {
          status: 'signed-in',
          user,
          keys: keys.status,
          keyFile: keys.keyFile,
          keySource: keys.keySource ?? null,
          masterKeyId: keys.masterKeyId ?? null,
        }
      }
    } catch (error) {
      // An owner session older than the elevated window cannot read key status: sign in again.
      if (error instanceof ApiError && (error.status === 401 || (error.status === 403 && error.code === 'reauth_required'))) {
        return { status: 'signed-out', notice: error.status === 401 ? 'expired' : 'reauth' }
      }
      if (SERVER_DOWN(error)) throw error
    }
    return { status: 'signed-in', user, keys: 'ready' }
  } catch (error) {
    if (error instanceof ApiError && error.network) return { status: 'unreachable' }
    if (error instanceof ApiError && error.status >= 500) return { status: 'unreachable', message: error.message }
    return { status: 'unreachable' }
  }
}

/** The session state. Outside a provider (older tests rendering pieces alone) it reads as local mode. */
const LOCAL: AuthValue = {
  state: { status: 'local' },
  refresh: async () => ({ status: 'local' }),
  signOut: async () => {},
  requireReauth: () => {},
}

export function useAuth(): AuthValue {
  return useContext(AuthContext) ?? LOCAL
}

/** The signed-in user; only for screens that render inside the guard. */
export function useUser(): Me {
  const { state } = useAuth()
  if (state.status !== 'signed-in') throw new Error('useUser needs a signed-in session')
  return state.user
}

/** Whether to show server features (sign-in, accounts); true once a server answered. */
export const isServerMode = (state: AuthState) => state.status !== 'local' && state.status !== 'probing'
