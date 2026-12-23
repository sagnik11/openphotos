/**
 * Session bootstrap and state. On load the client finds out:
 *
 *   1. Is there a server?                     GET /api/health            none -> local mode (no sign-in, as before),
 *        unless this browser has used a server here before (serverSeen.ts): then it cannot be reached
 *   2. Is someone signed in?                  GET /api/auth/get-session
 *   3. If not: is it in first-run setup?      GET /api/auth/setup/status needsSetup -> /setup, else /sign-in
 *   4. Who, and is the library usable?        GET /api/me, then keys:
 *        owner:  GET /api/admin/keys/state  (not "ready" -> the wizard's key step)
 *        others: GET /api/uploads           (409 setup_incomplete -> "the owner is finishing setup")
 *        an owner who signed in more than 12 hours ago may not read the key state: they learn what the others do,
 *        and sign in again only when the keys are not ready. Looking at photos needs no recent sign-in; the pages
 *        that do need one ask for it themselves (`ReauthPrompt`).
 *
 * The library opens only after all this, and each request can take a second. So where a server has answered before, 2 is
 * asked at the same time as 1 (its answer counts only once 1 is known), 3 only of those who are not signed in (a session
 * means that there is an owner), and both parts of 4 together (the session says which role to expect; `/api/me` has the
 * last word). What the answers mean keeps the order above. The list of the page that opens is asked for as soon as there
 * is a session (`store/early.ts`); its answers are dropped unless 4 ends with that same user signed in and the keys ready.
 *
 * A server that sleeps when idle needs up to a couple of minutes to start, and answers with an empty 502 or 503 (from
 * the proxy in front of it) until then: each request above is repeated until it is up. `onProgress` says which step is
 * running and what is in its way, for the start screen.
 *
 * The route guard (`resolveGuard`) turns that state into redirects; `AuthGate` renders it.
 */
import { createContext, useContext } from 'react'
import { ApiError } from '../api/http'
import { askEarly, type EarlyLibrary } from '../store/early'
import { probeServer } from '../upload/api'
import { rememberServer, serverSeen } from './serverSeen'
import { ROLES, extendSession, fetchKeyState, fetchMe, fetchSetupStatus, probeKeysReady, type KeySource, type KeyState, type Me, type Role } from './api'

/** The steps of the bootstrap, in order: is there a server, who is signed in, may they open the library. */
export const START_STEPS = ['connect', 'session', 'library'] as const
export type StartStep = (typeof START_STEPS)[number]
export type StartProgress = {
  step: StartStep
  /** The last try failed and another follows: the server is probably starting, or nothing answered. */
  trouble: 'starting' | 'unreachable' | null
}

/** Where the library stands for the signed-in user. */
export type KeysState = 'ready' | 'setup_required' | 'kit_unconfirmed' | 'owner_pending'

export type AuthState =
  /** Finding out. Neither the local library nor a sign-in screen may show yet: the start screen does. */
  | { status: 'probing'; progress?: StartProgress }
  /** No server behind this page: the browser-only library, no sign-in. */
  | { status: 'local' }
  /** Gave up: at which step, and whether the server kept answering that it is not there yet (`starting`). */
  /** `gone`: something answers here that is not the server this browser has used at this address. */
  | { status: 'unreachable'; message?: string; step?: StartStep; starting?: boolean; gone?: boolean }
  | { status: 'key_error'; code?: string; message?: string }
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
  /**
   * Runs the bootstrap again (after sign-in, setup, a retry). Resolves with the new state. The current screen stays
   * meanwhile, unless `restart` asks for the start screen with its steps.
   */
  refresh: (options?: { restart?: boolean }) => Promise<AuthState>
  signOut: () => Promise<void>
  /** Ends the local view of the session and asks for a new sign-in (a request needed a fresher session). */
  requireReauth: () => void
}

export const AuthContext = createContext<AuthValue | null>(null)

type PageAddress = { pathname: string; search: string }

export type Bootstrap = {
  probe: typeof probeServer
  setupStatus: typeof fetchSetupStatus
  session: () => Promise<{ user: { id: string; role?: string | null }; session?: { createdAt?: Date | string } } | null>
  me: typeof fetchMe
  keyState: typeof fetchKeyState
  keysReady: typeof probeKeysReady
  /** Asks for what the page that opens will show this user. */
  library?: (userId: string, at: PageAddress) => EarlyLibrary | null
}

export const defaultBootstrap: Bootstrap = {
  probe: probeServer,
  setupStatus: fetchSetupStatus,
  // The Better Auth client is loaded only where a server has answered, so local mode does not download it.
  session: async () => {
    const { authClient, callAuth } = await import('./client')
    const answer = await callAuth((fetchOptions) => authClient.getSession({ fetchOptions }), { sessionCall: false })
    // Once a day the session is due to live longer. Nobody has to wait for that; if it fails, the next start asks again.
    if (answer && 'needsRefresh' in answer && answer.needsRefresh === true) extendSession().catch(() => {})
    return answer
  },
  me: fetchMe,
  keyState: fetchKeyState,
  keysReady: probeKeysReady,
  library: askEarly,
}

export type BootstrapOptions = {
  /** The page that opens. */
  at?: PageAddress
  onProgress?: (progress: StartProgress) => void
  /** Ends the waiting between tries (the page is gone, or a newer run took over). */
  signal?: AbortSignal
  /** Test seam. */
  sleep?: (ms: number, signal?: AbortSignal) => Promise<void>
}

/** How long to keep asking a server that is starting. Cold starts take seconds to a couple of minutes. */
export const STARTING_FOR_MS = 4 * 60_000
const RETRY_MAX_MS = 10_000
/** Tries when nothing answers at all, about three seconds apart in total: the start screen then offers a retry. */
const UNREACHABLE_TRIES = 3

const pause = (ms: number, signal?: AbortSignal) =>
  new Promise<void>((resolve) => {
    const done = () => {
      clearTimeout(timer)
      signal?.removeEventListener('abort', done)
      resolve()
    }
    const timer = setTimeout(done, ms)
    signal?.addEventListener('abort', done, { once: true })
  })

/** An empty 502, 503 or 504 comes from the proxy in front of a server that is not up; the server itself sends a code. */
const troubleOf = (error: unknown): 'starting' | 'unreachable' | null => {
  if (!(error instanceof ApiError)) return null
  if (error.network) return 'unreachable'
  return error.code === undefined && [502, 503, 504].includes(error.status) ? 'starting' : null
}

const isApi = (error: unknown, status: number, code: string) => error instanceof ApiError && error.status === status && error.code === code
const KEYS_NOT_READY = (error: unknown) => isApi(error, 409, 'setup_incomplete')
const REAUTH = (error: unknown) => isApi(error, 403, 'reauth_required')

/** The server's `elevated_session_hours`. Only decides what is asked first: the server has the last word. */
const RECENT_MS = 12 * 3_600_000

/**
 * What an owner may know of the keys. Null: they are ready, and that is all. `old`: the session is probably too old to
 * read the state, so the question that everyone may ask comes first.
 */
async function askOwnerKeys(deps: Bootstrap, old: boolean): Promise<KeyState | null> {
  const ready = () =>
    deps.keysReady().catch((error: unknown) => {
      if (KEYS_NOT_READY(error)) return false
      throw error
    })
  if (old && (await ready())) return null
  try {
    return await deps.keyState()
  } catch (error) {
    if (!REAUTH(error) || old || !(await ready())) throw error
    return null
  }
}

const SERVER_DOWN = (error: unknown) => error instanceof ApiError && (error.network || error.status >= 500)

/** Works out the state described at the top of this file. */
export async function bootstrap(deps: Bootstrap = defaultBootstrap, options: BootstrapOptions = {}): Promise<AuthState> {
  const { at, onProgress, signal, sleep = pause } = options
  /** Ends the requests that still run once the state is known, or the page is gone. */
  const over = new AbortController()
  const end = () => over.abort()
  if (signal?.aborted) end()
  else signal?.addEventListener('abort', end, { once: true })
  const report = (progress: StartProgress) => {
    if (!over.signal.aborted) onProgress?.(progress)
  }
  let step: StartStep = 'connect'
  let gone = false
  /** Runs one request of a step, again and again while the server is starting. */
  const attempt = async <T,>(name: StartStep, run: () => Promise<T>): Promise<T> => {
    step = name
    report({ step, trouble: null })
    let waited = 0
    let silent = 0
    for (let tries = 1; ; tries++) {
      const began = Date.now()
      try {
        return await run()
      } catch (error) {
        const trouble = troubleOf(error)
        if (trouble === null || over.signal.aborted) throw error
        const wait = Math.min(RETRY_MAX_MS, (error as ApiError).retryAfterMs ?? 1000 * 2 ** (tries - 1))
        waited += Date.now() - began + wait
        silent = trouble === 'unreachable' ? silent + 1 : 0
        if (silent >= UNREACHABLE_TRIES || waited > STARTING_FOR_MS) throw error
        report({ step: name, trouble })
        await sleep(wait, over.signal)
        if (over.signal.aborted) throw error
      }
    }
  }
  /** Starts a request whose answer is looked at later, if at all. */
  const ahead = <T,>(name: StartStep, run: () => Promise<T>): Promise<T> => {
    const answer = attempt(name, run)
    answer.catch(() => {})
    return answer
  }
  /** Ours until the library has it; ends with the rest. */
  let early: EarlyLibrary | null = null
  over.signal.addEventListener('abort', () => early?.drop(), { once: true })
  /** Asked before the server is known to be up. If that failed, the question is asked again when it is. */
  let sooner = serverSeen() && !over.signal.aborted ? deps.session() : null
  sooner?.catch(() => {})
  const askSession = () => {
    const first = sooner
    sooner = null
    return first ? first.catch(() => deps.session()) : deps.session()
  }
  let sessionUser: string | null = null
  /** The library opens for `user`, with the early answers if they were asked for as the same user. */
  const opens = (user: Me): AuthState => {
    if (user.id === sessionUser && !over.signal.aborted) {
      early?.keep()
      early = null
    }
    return { status: 'signed-in', user, keys: 'ready' }
  }
  try {
    const probe = await attempt('connect', async () => {
      const found = await deps.probe()
      gone = found.kind === 'none' && serverSeen()
      if (found.kind === 'starting') throw new ApiError({ status: 503, retryAfterMs: found.retryAfterMs })
      if (found.kind === 'unreachable' || gone) throw new ApiError({ status: 0 })
      return found
    })
    if (probe.kind === 'none') return { status: 'local' }
    rememberServer()
    if (probe.kind === 'key_error') return { status: 'key_error', code: probe.code, message: probe.message }
    const session = await attempt('session', askSession)
    if (!session) {
      const setup = await attempt('session', deps.setupStatus)
      return setup.needsSetup ? { status: 'setup', tokenRequired: setup.setupTokenRequired } : { status: 'signed-out' }
    }
    sessionUser = session.user.id
    if (at && !over.signal.aborted) early = deps.library?.(sessionUser, at) ?? null
    const signedInAt = session.session?.createdAt
    const old = signedInAt !== undefined && Date.now() - new Date(signedInAt).getTime() > RECENT_MS
    const askKeys = (role: Role) => ahead<KeyState | null>('library', () => (role === 'owner' ? askOwnerKeys(deps, old) : deps.keysReady().then(() => null)))
    const expected = ROLES.find((role) => role === session.user.role)
    const expectedKeys = expected && askKeys(expected)
    let user: Me
    try {
      user = await attempt('library', deps.me)
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) return { status: 'signed-out', notice: 'expired' }
      throw error
    }
    const keysOf = expectedKeys && (expected === 'owner') === (user.role === 'owner') ? expectedKeys : askKeys(user.role)
    if (user.role !== 'owner') {
      try {
        await keysOf
      } catch (error) {
        if (KEYS_NOT_READY(error)) return { status: 'signed-in', user, keys: 'owner_pending' }
        // Any other answer (404, 503, ...) is not about key setup; the screens report it themselves.
      }
      return opens(user)
    }
    try {
      const keys = await keysOf
      if (keys?.status === 'setup_required' || keys?.status === 'kit_unconfirmed') {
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
      // The keys are not ready, and this session is too old to say why or to do something about it.
      if (REAUTH(error)) return { status: 'signed-out', notice: 'reauth' }
      if (error instanceof ApiError && error.status === 401) return { status: 'signed-out', notice: 'expired' }
      if (SERVER_DOWN(error)) throw error
    }
    return opens(user)
  } catch (error) {
    const starting = troubleOf(error) === 'starting'
    // The server's own words, when it sent any.
    const message = error instanceof ApiError && error.status >= 500 && error.code !== undefined ? error.message : undefined
    return { status: 'unreachable', step, ...(gone ? { gone } : {}), ...(starting ? { starting } : {}), ...(message ? { message } : {}) }
  } finally {
    end()
    signal?.removeEventListener('abort', end)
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
