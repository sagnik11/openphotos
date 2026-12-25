import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useLocation } from 'react-router'
import { onApiEvent } from '../api/http'
import { forgetPictures } from '../grid/firstPictures'
import { mlState } from '../ml/state'
import { forgetTags } from '../tags/state'
import { forgetEarly } from '../store/early'
import { serverForcedOff } from '../upload/api'
import { letGo } from '../upload/keep'
import { AuthContext, bootstrap, defaultBootstrap, type AuthState, type Bootstrap } from './session'

type ProviderProps = { children: ReactNode; deps?: Bootstrap }

export function AuthProvider({ children, deps = defaultBootstrap }: ProviderProps) {
  const [state, setState] = useState<AuthState>(() => ({ status: serverForcedOff() ? 'local' : 'probing' }))
  const live = useRef(true)
  const depsRef = useRef(deps)
  const location = useLocation()
  const at = useRef(location)
  useLayoutEffect(() => {
    at.current = location
  }, [location])
  /** The bootstrap that is running; a newer one takes over. */
  const running = useRef<AbortController | null>(null)

  const refresh = useCallback(async ({ restart = false }: { restart?: boolean } = {}) => {
    running.current?.abort()
    const run = new AbortController()
    running.current = run
    if (restart) setState({ status: 'probing' })
    const next = await bootstrap(depsRef.current, {
      at: at.current,
      signal: run.signal,
      // Only the start screen shows progress; a refresh behind another screen does not replace it.
      onProgress: (progress) => {
        if (!run.signal.aborted) setState((current) => (current.status === 'probing' ? { status: 'probing', progress } : current))
      },
    })
    if (!run.signal.aborted) setState(next)
    return next
  }, [])

  useEffect(() => {
    live.current = true
    if (!serverForcedOff()) void refresh()
    return () => {
      live.current = false
      running.current?.abort()
    }
  }, [refresh])

  // The network came back while the "cannot reach your server" screen is up: try again without being asked.
  const stuck = state.status === 'unreachable'
  useEffect(() => {
    if (!stuck) return
    const retry = () => void refresh({ restart: true })
    window.addEventListener('online', retry)
    return () => window.removeEventListener('online', retry)
  }, [stuck, refresh])

  // A request answered 401 (the session ended elsewhere) or 409 setup_incomplete (the keys are not ready).
  useEffect(
    () =>
      onApiEvent((event) => {
        setState((current) => {
          if (current.status !== 'signed-in') return current
          if (event === 'unauthenticated') return { status: 'signed-out', notice: 'expired' }
          if (current.keys === 'ready') return { ...current, keys: current.user.role === 'owner' ? 'setup_required' : 'owner_pending' }
          return current
        })
      }),
    [],
  )

  const signedOut = state.status === 'signed-out'
  useEffect(() => {
    if (!signedOut) return
    forgetPictures()
    mlState.forget()
  }, [signedOut])

  // Another tab may have signed in as somebody else: no signing out is seen here then.
  const userId = state.status === 'signed-in' ? state.user.id : null
  useEffect(() => forgetTags, [userId])

  const open = state.status === 'signed-in' && state.keys === 'ready'
  useEffect(() => {
    if (!open) forgetEarly()
  }, [open])

  const signOut = useCallback(async () => {
    try {
      const { authClient, callAuth } = await import('./client')
      await callAuth((fetchOptions) => authClient.signOut({ fetchOptions }), { sessionCall: false })
    } catch {
      // The cookie may already be gone; the local view ends either way.
    }
    letGo()
    if (live.current) setState({ status: 'signed-out' })
  }, [])

  const requireReauth = useCallback(() => setState({ status: 'signed-out', notice: 'reauth' }), [])

  const value = useMemo(() => ({ state, refresh, signOut, requireReauth }), [state, refresh, signOut, requireReauth])
  return <AuthContext value={value}>{children}</AuthContext>
}
