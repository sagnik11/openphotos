import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiError, CSRF_HEADER, apiRequest, errorFromResponse, onApiEvent, parseRetryAfter, postJson } from './http'
import { mockServer } from '../test/server'

afterEach(() => vi.restoreAllMocks())

describe('apiRequest', () => {
  it('sends the CSRF header on unsafe methods and credentials same-origin, never on GET', async () => {
    const server = mockServer({ 'GET /api/x': { body: {} }, 'POST /api/x': { body: {} }, 'DELETE /api/x': { status: 204 }, 'PUT /api/x': { body: {} }, 'PATCH /api/x': { body: {} } })
    await apiRequest('/api/x')
    await postJson('/api/x', { a: 1 })
    await apiRequest('/api/x', { method: 'DELETE' })
    await apiRequest('/api/x', { method: 'PUT', json: {} })
    await apiRequest('/api/x', { method: 'PATCH', json: {} })
    const [get, ...unsafe] = server.calls
    expect(get!.headers[CSRF_HEADER.toLowerCase()]).toBeUndefined()
    for (const call of unsafe) expect(call.headers[CSRF_HEADER.toLowerCase()]).toBe('1')
    const init = server.spy.mock.calls[0]![1]!
    expect(init.credentials).toBe('same-origin')
    expect(server.calls[1]!.body).toEqual({ a: 1 })
  })

  it('normalises both error shapes and lower-cases codes', async () => {
    mockServer({
      'POST /api/auth/a': { status: 401, body: { code: 'INVALID_EMAIL_OR_PASSWORD', message: 'nope' } },
      'POST /api/b': { status: 409, body: { detail: { code: 'setup_incomplete', message: 'later', extra: 7 } } },
      'POST /api/c': { status: 422, body: { detail: [{ loc: ['body'], msg: 'bad' }] } },
      'POST /api/d': { status: 429, body: { code: 'RATE_LIMIT', message: 'slow' }, headers: { 'X-Retry-After': '12' } },
    })
    await expect(postJson('/api/auth/a', {}, { emit: false })).rejects.toMatchObject({ status: 401, code: 'invalid_email_or_password' })
    await expect(postJson('/api/b', {}, { emit: false })).rejects.toMatchObject({ status: 409, code: 'setup_incomplete', detail: { extra: 7 } })
    await expect(postJson('/api/c', {})).rejects.toMatchObject({ status: 422, code: 'validation_error' })
    await expect(postJson('/api/d', {})).rejects.toMatchObject({ status: 429, retryAfterMs: 12_000 })
  })

  it('reports a network failure as status 0', async () => {
    vi.spyOn(globalThis, 'fetch').mockRejectedValue(new TypeError('failed'))
    const error = await postJson('/api/x', {}).catch((e: unknown) => e)
    expect(error).toBeInstanceOf(ApiError)
    expect((error as ApiError).network).toBe(true)
  })

  it('tells listeners about a 401 and about setup_incomplete, unless asked not to', async () => {
    mockServer({ 'GET /api/a': { status: 401, body: { detail: { code: 'unauthenticated', message: '' } } }, 'GET /api/b': { status: 409, body: { detail: { code: 'setup_incomplete', message: '' } } } })
    const seen: string[] = []
    const off = onApiEvent((event) => seen.push(event))
    await apiRequest('/api/a').catch(() => {})
    await apiRequest('/api/b').catch(() => {})
    await apiRequest('/api/a', { emit: false }).catch(() => {})
    off()
    expect(seen).toEqual(['unauthenticated', 'setup-incomplete'])
  })
})

describe('helpers', () => {
  it('parses Retry-After as seconds or a date', () => {
    expect(parseRetryAfter('30')).toBe(30_000)
    expect(parseRetryAfter(null)).toBeUndefined()
    expect(parseRetryAfter(new Date(Date.now() + 5000).toUTCString())!).toBeGreaterThan(3000)
    expect(errorFromResponse(500, 'not json', null).code).toBeUndefined()
  })
})
