import { afterEach, expect, it, vi } from 'vitest'
import { defaultBootstrap } from './session'

afterEach(() => vi.unstubAllGlobals())

const signedIn = { user: { id: 'u', role: 'owner' }, session: { createdAt: '2026-01-01T00:00:00Z' } }

/** An auth service that answers `body` to GET /get-session and `extended` to the POST. */
function service(body: unknown, extended = 200) {
  const calls: { method: string; path: string; csrf: string | null }[] = []
  vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    const request = input instanceof Request ? input : new Request(new URL(String(input), 'http://localhost'), init)
    calls.push({ method: request.method, path: new URL(request.url).pathname, csrf: request.headers.get('X-OpenPhotos-CSRF') })
    const status = request.method === 'POST' ? extended : 200
    return new Response(JSON.stringify(status === 200 ? body : { code: 'FAILED' }), { status, headers: { 'Content-Type': 'application/json' } })
  })
  return calls
}

it.each([200, 401, 500])('lets a session that is due live longer, after its answer, whatever comes of it (%i)', async (extended) => {
  const calls = service({ ...signedIn, needsRefresh: true }, extended)
  expect((await defaultBootstrap.session())?.user.id).toBe('u')
  await vi.waitFor(() => expect(calls).toHaveLength(2))
  expect(calls[1]).toEqual({ method: 'POST', path: '/api/auth/get-session', csrf: '1' })
})

it.each([[{ ...signedIn, needsRefresh: false }], [signedIn], [null]])('writes nothing otherwise', async (body) => {
  const calls = service(body)
  await defaultBootstrap.session()
  await new Promise((resolve) => setTimeout(resolve, 20))
  expect(calls.map((call) => call.method)).toEqual(['GET'])
})
