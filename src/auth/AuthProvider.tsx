import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { onApiEvent } from '../api/http'
import { AuthContext, bootstrap, defaultBootstrap, setHint, type AuthState, type Bootstrap } from './session'

type ProviderProps = { children: ReactNode; deps?: Bootstrap }

export function AuthProvider({ children, deps = defaultBootstrap }: ProviderProps) {
  const [state, setState] = useState<AuthState>({ status: 'probing' })
  const live = useRef(true)
  const depsRef = useRef(deps)

  const refresh = useCallback(async () => {
    const next = await bootstrap(depsRef.current)
    if (live.current) {
      setHint(next.status !== 'local')
      setState(next)
    }
    return next
  }, [])

  useEffect(() => {
    live.current = true
    void refresh()
    return () => {
      live.current = false
    }
  }, [refresh])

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

  const signOut = useCallback(async () => {
    try {
      const { authClient, callAuth } = await import('./client')
      await callAuth((fetchOptions) => authClient.signOut({ fetchOptions }), { sessionCall: false })
    } catch {
      // The cookie may already be gone; the local view ends either way.
    }
    if (live.current) setState({ status: 'signed-out' })
  }, [])

  const requireReauth = useCallback(() => setState({ status: 'signed-out', notice: 'reauth' }), [])

  const value = useMemo(() => ({ state, refresh, signOut, requireReauth }), [state, refresh, signOut, requireReauth])
  return <AuthContext value={value}>{children}</AuthContext>
}
