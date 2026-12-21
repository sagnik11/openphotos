import { useEffect, type ReactNode } from 'react'
import { Navigate, useLocation } from 'react-router'
import { KeyError, OwnerFinishing, Splash, Unreachable } from '../pages/auth/StatusPages'
import { isPublicAuthPath, isSetupPath, resolveGuard } from './guard'
import { SERVER_HINT_KEY, useAuth } from './session'

/**
 * Applies the route guard: redirects per `resolveGuard`, and replaces the page with a status screen when the
 * server cannot be reached, refuses to run, or (for members) is still being set up by the owner.
 * In local mode and while probing without a server hint it renders its children untouched.
 */
export function AuthGate({ children }: { children: ReactNode }) {
  const { state } = useAuth()
  const location = useLocation()
  const target = resolveGuard(state, location)

  // The hint is also dropped by the provider; this keeps it in step if a deployment loses its server.
  useEffect(() => {
    if (state.status === 'local') {
      try {
        localStorage.removeItem(SERVER_HINT_KEY)
      } catch {
        // ignore
      }
    }
  }, [state.status])

  if (target) return <Navigate to={target} replace />

  switch (state.status) {
    case 'probing': {
      let hinted = false
      try {
        hinted = localStorage.getItem(SERVER_HINT_KEY) === '1'
      } catch {
        // ignore
      }
      // An auth screen cannot render before we know there is a server; the shell can (it is the local app).
      return hinted || isPublicAuthPath(location.pathname) || isSetupPath(location.pathname) ? <Splash /> : <>{children}</>
    }
    case 'unreachable':
      return <Unreachable />
    case 'key_error':
      return <KeyError message={state.message} />
    case 'signed-in':
      if (state.keys === 'owner_pending' && !isPublicAuthPath(location.pathname)) return <OwnerFinishing />
      return <>{children}</>
    default:
      return <>{children}</>
  }
}
