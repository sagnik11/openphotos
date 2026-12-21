/**
 * The Better Auth browser client for the auth service (`/api/auth/*`, auth/README.md). It is the official
 * `better-auth` client (MIT) with the admin and passkey client plugins; the OpenPhotos routes (setup, invites,
 * reset links) are plain requests in `src/auth/openphotosApi.ts`.
 *
 * `better-auth/client` is the framework-neutral entry of the same package as `better-auth/react`; session state
 * lives in our own provider (`AuthProvider`), so the React hooks (and their window-focus refetching) are not needed.
 * The fetch is looked up at call time so tests can stub `fetch`, and every request carries the CSRF header the
 * auth service demands on POST (src/api/http.ts).
 */
import { passkeyClient } from '@better-auth/passkey/client'
import { adminClient } from 'better-auth/client/plugins'
import { createAuthClient } from 'better-auth/client'
import { CSRF_HEADER, ApiError, emitApiEvent, parseRetryAfter } from '../api/http'

export const AUTH_BASE_PATH = '/api/auth'

export const authClient = createAuthClient({
  baseURL: typeof window === 'undefined' ? 'http://localhost' : window.location.origin,
  basePath: AUTH_BASE_PATH,
  fetchOptions: {
    credentials: 'same-origin',
    headers: { [CSRF_HEADER]: '1' },
    customFetchImpl: (...args: Parameters<typeof fetch>) => fetch(...args),
  },
  plugins: [adminClient(), passkeyClient()],
})

type AuthErrorShape = { status?: number; statusText?: string; code?: string; message?: string }
type AuthResult<T> = { data: T | null; error: AuthErrorShape | null }

/**
 * Runs a Better Auth client call and turns its `{data, error}` answer into a value or an `ApiError` (so every
 * screen handles one error type). `X-Retry-After` of a 429 is captured through the call's `onError` hook.
 */
export async function callAuth<T>(
  run: (fetchOptions: { onError: (context: { response: Response }) => void }) => Promise<AuthResult<T>>,
  /** A 401 means the session ended (tells the session provider), except on the sign-in calls, where it means "wrong password". */
  { sessionCall = true }: { sessionCall?: boolean } = {},
): Promise<T> {
  let retryAfter: string | null = null
  let result: AuthResult<T>
  try {
    result = await run({
      onError: ({ response }) => {
        retryAfter = response.headers.get('X-Retry-After') ?? response.headers.get('Retry-After')
      },
    })
  } catch {
    throw new ApiError({ status: 0 })
  }
  if (result.error) {
    const { status, code, message } = result.error
    if (status === 401 && sessionCall) emitApiEvent('unauthenticated')
    // A failed fetch (offline) arrives as an error without a status.
    throw new ApiError({ status: status ?? 0, code, message, retryAfterMs: parseRetryAfter(retryAfter) })
  }
  return result.data as T
}
