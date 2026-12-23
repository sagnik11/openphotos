import type { ReactNode } from 'react'
import { Navigate, useLocation } from 'react-router'
import { StartScreen } from '../pages/auth/StartScreen'
import { KeyError, OwnerFinishing, Unreachable } from '../pages/auth/StatusPages'
import { isPublicAuthPath, resolveGuard } from './guard'
import { useAuth } from './session'

/**
 * Applies the route guard: redirects per `resolveGuard`, and replaces the page with a status screen while the client
 * finds out where it stands, when the server cannot be reached, refuses to run, or (for members) is still being set up
 * by the owner. Until it is certain there is no server, the browser-only library does not show: it would look like the
 * person's own library, empty.
 */
export function AuthGate({ children }: { children: ReactNode }) {
  const { state } = useAuth()
  const location = useLocation()
  const target = resolveGuard(state, location)
  if (target) return <Navigate to={target} replace />

  switch (state.status) {
    case 'probing':
      return <StartScreen progress={state.progress} />
    case 'unreachable':
      return <Unreachable step={state.step} starting={state.starting} gone={state.gone} message={state.message} />
    case 'key_error':
      return <KeyError code={state.code} message={state.message} />
    case 'signed-in':
      if (state.keys === 'owner_pending' && !isPublicAuthPath(location.pathname)) return <OwnerFinishing />
      return <>{children}</>
    default:
      return <>{children}</>
  }
}
