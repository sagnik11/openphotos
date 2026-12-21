/**
 * The one place the web client sends HTTP to the OpenPhotos server. Everything is same-origin (the CSP allows
 * `connect-src 'self'`), so requests carry the session cookie (`credentials: 'same-origin'`).
 *
 * Every unsafe request (anything but GET, HEAD and OPTIONS) sends `X-OpenPhotos-CSRF: 1`: FastAPI and the auth
 * service both refuse a POST, PUT, PATCH or DELETE without it (server/README.md, "Endpoints here"; auth/README.md,
 * "Security design"). The Better Auth client (`src/auth/client.ts`) gets the header from here too.
 *
 * Errors arrive in two shapes and are normalised into `ApiError`:
 *   auth service   {"code": "UPPER_SNAKE", "message": "..."}
 *   FastAPI        {"detail": {"code": "lower_snake", "message": "...", ...}}   (422 keeps FastAPI's list)
 * Codes are lower-cased so the client has one catalogue (`error.code.*` in the message catalogue).
 */

export const CSRF_HEADER = 'X-OpenPhotos-CSRF'

const SAFE_METHODS = new Set(['GET', 'HEAD', 'OPTIONS'])

/** Headers every request to the server carries; the CSRF header is added for unsafe methods. */
export function serverHeaders(method: string, extra: Record<string, string> = {}): Record<string, string> {
  const headers: Record<string, string> = { Accept: 'application/json', ...extra }
  if (!SAFE_METHODS.has(method.toUpperCase())) headers[CSRF_HEADER] = '1'
  return headers
}

export type ApiErrorInit = {
  status?: number
  code?: string
  message?: string
  retryAfterMs?: number
  detail?: Record<string, unknown>
}

/** A request that failed. `status` is 0 when no answer arrived (offline, server down, blocked). */
export class ApiError extends Error {
  readonly status: number
  /** Lower-case machine code, or undefined when the server sent none. */
  readonly code: string | undefined
  /** Milliseconds the server asked us to wait (`Retry-After`, `X-Retry-After`). */
  readonly retryAfterMs: number | undefined
  /** The rest of the error body (`report`, `maxBytes`, ...). */
  readonly detail: Record<string, unknown>

  constructor(init: ApiErrorInit = {}) {
    super(init.message ?? (init.status ? `HTTP ${init.status}` : 'network error'))
    this.name = 'ApiError'
    this.status = init.status ?? 0
    this.code = init.code?.toLowerCase()
    this.retryAfterMs = init.retryAfterMs
    this.detail = init.detail ?? {}
  }

  get network(): boolean {
    return this.status === 0
  }
}

export function isApiError(error: unknown): error is ApiError {
  return error instanceof ApiError
}

/** Parses `Retry-After` / `X-Retry-After`: delta-seconds or an HTTP date. */
export function parseRetryAfter(value: string | null | undefined): number | undefined {
  if (!value) return undefined
  const seconds = Number(value)
  if (Number.isFinite(seconds)) return Math.max(0, seconds * 1000)
  const at = Date.parse(value)
  return Number.isNaN(at) ? undefined : Math.max(0, at - Date.now())
}

type Json = Record<string, unknown>
const isObject = (value: unknown): value is Json => typeof value === 'object' && value !== null && !Array.isArray(value)

/** Builds an `ApiError` from a non-2xx answer in either error shape. */
export function errorFromResponse(status: number, body: unknown, retryAfter: string | null): ApiError {
  let source: Json = {}
  if (isObject(body)) {
    if (isObject(body.detail)) source = body.detail
    else if (typeof body.code === 'string' || typeof body.message === 'string') source = body
    else if (typeof body.detail === 'string') source = { message: body.detail }
    else if (Array.isArray(body.detail)) source = { code: 'validation_error' }
  }
  const { code, message, ...rest } = source
  return new ApiError({
    status,
    code: typeof code === 'string' ? code : undefined,
    message: typeof message === 'string' ? message : undefined,
    retryAfterMs: parseRetryAfter(retryAfter),
    detail: rest,
  })
}

// --- Events ---------------------------------------------------------------------------------------------------

export type ApiEvent = 'unauthenticated' | 'setup-incomplete'
const listeners = new Set<(event: ApiEvent) => void>()

/** Subscribes to session-level outcomes of any request (the session provider reacts to them). */
export function onApiEvent(listener: (event: ApiEvent) => void): () => void {
  listeners.add(listener)
  return () => void listeners.delete(listener)
}

export function emitApiEvent(event: ApiEvent) {
  for (const listener of [...listeners]) listener(event)
}

// --- Requests -------------------------------------------------------------------------------------------------

export type RequestOptions = {
  method?: string
  /** Sent as the JSON body. */
  json?: unknown
  /** A raw body (uploads); mutually exclusive with `json`. */
  body?: BodyInit
  signal?: AbortSignal
  headers?: Record<string, string>
  /** Test seam; defaults to the global `fetch`, looked up at call time. */
  fetchImpl?: typeof fetch
  /**
   * Tells the session provider about a 401 or a 409 `setup_incomplete` (default true). Off for requests whose
   * 401 is an expected answer.
   */
  emit?: boolean
}

export type ApiResponse<T> = { status: number; data: T; headers: Headers }

function parseJson(text: string): unknown {
  try {
    return text ? JSON.parse(text) : null
  } catch {
    return null
  }
}

/** Sends one request. Resolves with the parsed JSON body on 2xx and throws `ApiError` otherwise. */
export async function apiRequest<T = unknown>(path: string, options: RequestOptions = {}): Promise<ApiResponse<T>> {
  const method = (options.method ?? 'GET').toUpperCase()
  const extra: Record<string, string> = { ...options.headers }
  if (options.json !== undefined) extra['Content-Type'] = 'application/json'
  const doFetch = options.fetchImpl ?? ((...args: Parameters<typeof fetch>) => fetch(...args))
  let response: Response
  try {
    response = await doFetch(path, {
      method,
      headers: serverHeaders(method, extra),
      body: options.json !== undefined ? JSON.stringify(options.json) : options.body,
      credentials: 'same-origin',
      signal: options.signal,
    })
  } catch (error) {
    if (options.signal?.aborted) throw error
    throw new ApiError({ status: 0 })
  }
  const text = await response.text().catch(() => '')
  const body = parseJson(text)
  if (!response.ok) {
    const error = errorFromResponse(response.status, body, response.headers.get('Retry-After') ?? response.headers.get('X-Retry-After'))
    if (options.emit !== false) {
      if (response.status === 401) emitApiEvent('unauthenticated')
      else if (response.status === 409 && error.code === 'setup_incomplete') emitApiEvent('setup-incomplete')
    }
    throw error
  }
  return { status: response.status, data: body as T, headers: response.headers }
}

export const getJson = <T>(path: string, options: Omit<RequestOptions, 'method' | 'json' | 'body'> = {}) =>
  apiRequest<T>(path, options).then((r) => r.data)

export const postJson = <T>(path: string, json?: unknown, options: Omit<RequestOptions, 'method' | 'json' | 'body'> = {}) =>
  apiRequest<T>(path, { ...options, method: 'POST', json }).then((r) => r.data)
