import type { TFunction } from 'i18next'
import i18n from 'i18next'
import { ApiError, isApiError } from '../api/http'

/** True when the server wants a fresher session for this action (owner and admin routes, passkey changes). */
export const needsReauth = (error: unknown): boolean =>
  isApiError(error) && error.status === 403 && (error.code === 'reauth_required' || error.code === 'session_not_fresh')

/** Seconds to wait, rounded up, from a 429's retry hint; undefined when the server gave none. */
export const retrySeconds = (error: ApiError): number | undefined =>
  error.retryAfterMs === undefined ? undefined : Math.max(1, Math.ceil(error.retryAfterMs / 1000))

/**
 * The text for an error, in the user's language. Server codes map to `error.code.<code>`; anything unknown falls
 * back to a generic message by kind (offline, rate limit, server, other), never to the server's English text,
 * which may name internals. Sign-in uses its own generic wording so nothing says whether an email exists.
 */
export function errorText(t: TFunction, error: unknown): string {
  if (!isApiError(error)) return t('error.generic')
  if (error.network) return t('error.network')
  if (error.status === 429 || error.code === 'rate_limit_exceeded') {
    const seconds = retrySeconds(error)
    return seconds === undefined ? t('error.rateLimited') : t('error.rateLimitedIn', { seconds })
  }
  if (error.code) {
    if (i18n.exists(`error.code.${error.code}`)) return t(`error.code.${error.code}` as never)
  }
  if (error.status >= 500) return t('error.server')
  return t('error.generic')
}

const PASSWORD_CODES = new Set(['password_too_short', 'password_too_long', 'password_too_common'])

/** Maps password-policy errors onto the password field (as `FormProblem`s); other errors return null (summary only). */
export function fieldProblems(t: TFunction, error: unknown, map: { password?: string; current?: string; email?: string }) {
  if (!isApiError(error) || !error.code) return null
  if (map.password && PASSWORD_CODES.has(error.code)) return [{ fieldId: map.password, message: errorText(t, error) }]
  if (map.current && error.code === 'invalid_password') return [{ fieldId: map.current, message: errorText(t, error) }]
  if (map.email && error.code === 'email_taken') return [{ fieldId: map.email, message: errorText(t, error) }]
  return null
}
