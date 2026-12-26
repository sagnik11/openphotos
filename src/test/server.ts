import { vi } from 'vitest'

export type Call = { method: string; path: string; query: URLSearchParams; headers: Record<string, string>; body: unknown }
type Reply = { status?: number; body?: unknown; headers?: Record<string, string> }
type Handler = Reply | ((call: Call) => Reply)

/**
 * Replaces `fetch` with a router keyed by `"METHOD /path"`. Unknown routes answer 404. Returns the call log, so a
 * test can check what was sent (the CSRF header, the body).
 */
export function mockServer(routes: Record<string, Handler>) {
  vi.stubEnv('VITE_OPENPHOTOS_UPLOADS', '')
  const calls: Call[] = []
  const impl = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const request = input instanceof Request ? input : null
    const url = new URL(request?.url ?? String(input), 'http://localhost')
    const method = (init?.method ?? request?.method ?? 'GET').toUpperCase()
    const headers: Record<string, string> = {}
    const source = new Headers(init?.headers ?? request?.headers)
    source.forEach((value, key) => (headers[key.toLowerCase()] = value))
    let body: unknown = undefined
    const raw = init?.body ?? (request ? await request.clone().text() : undefined)
    if (typeof raw === 'string' && raw) body = JSON.parse(raw)
    const call = { method, path: url.pathname, query: url.searchParams, headers, body }
    calls.push(call)
    const handler = routes[`${method} ${url.pathname}`]
    const reply = typeof handler === 'function' ? handler(call) : (handler ?? { status: 404, body: { code: 'NOT_FOUND', message: 'Not found.' } })
    const status = reply.status ?? 200
    return new Response(status === 204 ? null : JSON.stringify(reply.body ?? null), {
      status,
      headers: { 'Content-Type': 'application/json', ...reply.headers },
    })
  }
  const spy = vi.spyOn(globalThis, 'fetch').mockImplementation(impl as typeof fetch)
  return { calls, spy, routes, find: (method: string, path: string) => calls.filter((c) => c.method === method && c.path === path) }
}

export const owner = { id: 'u1', email: 'owner@example.com', displayName: 'Olive', role: 'owner', libraryId: 'l1', createdAt: '2026-01-01T00:00:00Z' }
export const member = { ...owner, id: 'u2', email: 'm@example.com', displayName: 'Max', role: 'member' }

/** The routes of a healthy server with someone signed in (override per test). */
export function signedInRoutes(user: typeof owner = owner): Record<string, Handler> {
  return {
    'GET /api/health': { body: { status: 'ok', version: 'test' } },
    'GET /api/auth/setup/status': { body: { needsSetup: false, setupTokenRequired: true, mail: false } },
    'GET /api/auth/get-session': {
      body: { session: { id: 's1', token: 't1', userId: user.id, createdAt: new Date().toISOString() }, user: { id: user.id, email: user.email, name: user.displayName, role: user.role } },
    },
    'GET /api/me': { body: user },
    'GET /api/admin/keys': { body: { status: 'ready', message: 'ok', keyFile: null, kitConfirmedAt: null, challenge: null } },
    'GET /api/admin/keys/state': { body: { status: 'ready', keyFile: null, keySource: 'file', masterKeyId: null } },
    'GET /api/uploads': { body: [] },
    // An empty server library (OP-030).
    'GET /api/library': { body: { assets: 0, favorites: 0, albums: 0, syncToken: '0', storage: 'connected' } },
    'GET /api/assets': { body: { items: [], nextCursor: null, syncToken: '0' } },
    'GET /api/albums': { body: [] },
    'GET /api/changes': { body: { assets: [], removedAssets: [], albums: [], removedAlbums: [], next: '0', more: false } },
  }
}
