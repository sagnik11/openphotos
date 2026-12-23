import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createHttpTransport, detectServer, probeServer, CSRF_HEADER } from './api'
import { TransportError } from './transport'

const json = (status: number, body: unknown, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json', ...headers } })
const signal = new AbortController().signal
const upload = {
  id: 'u1',
  state: 'uploading',
  partSize: 8388608,
  receivedParts: [1, 2],
  expiresAt: '2026-12-28T00:00:00Z',
  assetId: null,
  duplicate: false,
  failure: null,
}

afterEach(() => vi.unstubAllGlobals())

describe('http transport', () => {
  it('creates a session with the contract body, CSRF header and same-origin credentials', async () => {
    const fetchMock = vi.fn(async () => json(201, { duplicate: false, assetId: null, upload }))
    const t = createHttpTransport(fetchMock as unknown as typeof fetch)
    const result = await t.create(
      { fileName: 'a.jpg', size: 10, mime: 'image/jpeg', sha256: 'ab', lastModified: 5, relativePath: 'Trip/a.jpg' },
      { signal },
    )
    expect(result).toMatchObject({ duplicate: false, session: { id: 'u1', partSize: 8388608, receivedParts: [1, 2] } })
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit]
    expect(url).toBe('/api/uploads')
    expect(init.credentials).toBe('same-origin')
    expect((init.headers as Record<string, string>)[CSRF_HEADER]).toBe('1')
    expect(JSON.parse(init.body as string)).toEqual({
      fileName: 'a.jpg',
      size: 10,
      mime: 'image/jpeg',
      sha256: 'ab',
      lastModified: 5,
      hints: { relativePath: 'Trip/a.jpg' },
    })
  })

  it('reads a duplicate answer, the check list and a verifying completion', async () => {
    const answers = [
      json(200, { duplicate: true, assetId: 'x', upload: null }),
      json(200, { known: { ab: 'asset' } }),
      json(202, { state: 'verifying', assetId: null, duplicate: false }),
      json(200, { state: 'complete', assetId: 'z', duplicate: true, restored: true }),
    ]
    const fetchMock = vi.fn(async () => answers.shift()!)
    const t = createHttpTransport(fetchMock as unknown as typeof fetch)
    expect(await t.create({ fileName: 'a.jpg', size: 1, mime: '' }, { signal })).toEqual({ duplicate: true, assetId: 'x', restored: false })
    expect(await t.check(['ab'], { signal })).toEqual({ ab: 'asset' })
    expect(JSON.parse((fetchMock.mock.calls[1] as unknown as [string, RequestInit])[1].body as string)).toEqual({ sha256: ['ab'] })
    expect(await t.complete('u1', { signal })).toEqual({ state: 'verifying' })
    expect(await t.complete('u1', { signal })).toEqual({ state: 'complete', assetId: 'z', duplicate: true, restored: true })
  })

  it('turns error answers into TransportErrors with code, detail and Retry-After', async () => {
    const t = createHttpTransport((async () =>
      json(429, { detail: { code: 'rate_limited', message: 'slow down', limit: 3 } }, { 'Retry-After': '4' })) as unknown as typeof fetch)
    const error = (await t.status('u1', { signal }).catch((e) => e)) as TransportError
    expect(error).toBeInstanceOf(TransportError)
    expect(error).toMatchObject({ kind: 'http', status: 429, code: 'rate_limited', retryAfterMs: 4000, message: 'slow down' })
    expect(error.detail.limit).toBe(3)
  })

  it('reports a dropped connection as a network error', async () => {
    const t = createHttpTransport((async () => {
      throw new TypeError('Failed to fetch')
    }) as unknown as typeof fetch)
    expect(await t.status('u1', { signal }).catch((e) => e)).toMatchObject({ kind: 'network' })
  })

  it('lists open sessions and aborts with DELETE', async () => {
    const fetchMock = vi.fn(async (_url: string, init?: RequestInit) =>
      init?.method === 'DELETE' ? new Response(null, { status: 204 }) : json(200, [upload]),
    )
    const t = createHttpTransport(fetchMock as unknown as typeof fetch)
    expect((await t.list({ signal }))[0].id).toBe('u1')
    await t.abort('u1')
    expect(fetchMock.mock.calls[1]).toEqual(['/api/uploads/u1', expect.objectContaining({ method: 'DELETE' })])
  })
})

describe('part upload (XHR)', () => {
  type Handler = ((e?: unknown) => void) | null
  class FakeXhr {
    static last: FakeXhr
    headers: Record<string, string> = {}
    upload: { onprogress: ((e: { loaded: number }) => void) | null } = { onprogress: null }
    onload: Handler = null
    onerror: Handler = null
    ontimeout: Handler = null
    status = 0
    responseText = ''
    method = ''
    url = ''
    body: unknown
    constructor() {
      FakeXhr.last = this
    }
    open(m: string, u: string) {
      this.method = m
      this.url = u
    }
    setRequestHeader(k: string, v: string) {
      this.headers[k] = v
    }
    getResponseHeader(name: string) {
      return name === 'Retry-After' ? '2' : null
    }
    send(b: unknown) {
      this.body = b
    }
    abort() {}
  }

  it('PUTs the raw part to a 1-based index with progress, and resolves with the stored size', async () => {
    vi.stubGlobal('XMLHttpRequest', FakeXhr)
    const t = createHttpTransport()
    const onProgress = vi.fn()
    const blob = new Blob([new Uint8Array(10)])
    const done = t.putPart('u1', 3, blob, { signal, onProgress })
    const xhr = FakeXhr.last
    expect(xhr.method).toBe('PUT')
    expect(xhr.url).toBe('/api/uploads/u1/parts/3')
    expect(xhr.headers[CSRF_HEADER]).toBe('1')
    expect(xhr.body).toBe(blob)
    xhr.upload.onprogress?.({ loaded: 4 })
    xhr.status = 200
    xhr.responseText = JSON.stringify({ partNumber: 3, size: 10, sha256: 'x', alreadyStored: false })
    xhr.onload?.()
    expect(await done).toEqual({ size: 10 })
    expect(onProgress).toHaveBeenCalledWith(4)
  })

  it('rejects with the status, code and Retry-After of an error answer', async () => {
    vi.stubGlobal('XMLHttpRequest', FakeXhr)
    const done = createHttpTransport().putPart('u1', 1, new Blob(['x']), { signal, onProgress: () => {} })
    const xhr = FakeXhr.last
    xhr.status = 409
    xhr.responseText = JSON.stringify({ detail: { code: 'part_mismatch', message: 'changed' } })
    xhr.onload?.()
    await expect(done).rejects.toMatchObject({ status: 409, code: 'part_mismatch', retryAfterMs: 2000 })
  })

  const sendWhole = () => {
    vi.stubGlobal('XMLHttpRequest', FakeXhr)
    const request = { fileName: 'Été 1.jpg', size: 10, mime: 'image/jpeg', sha256: 'ab', lastModified: 5, relativePath: 'a/Été 1.jpg' }
    const done = createHttpTransport().sendWhole!(request, new Blob(['x']), { signal, onProgress: () => {} })
    const answer = (status: number, body: unknown) => {
      FakeXhr.last.status = status
      FakeXhr.last.responseText = typeof body === 'string' ? body : JSON.stringify(body)
      FakeXhr.last.onload?.()
      return done
    }
    return { xhr: FakeXhr.last, answer }
  }

  it('sends a small file as a whole, with what a session would be told in a header', async () => {
    const { xhr, answer } = sendWhole()
    expect([xhr.method, xhr.url, xhr.headers[CSRF_HEADER]]).toEqual(['PUT', '/api/uploads/file', '1'])
    const bytes = Uint8Array.from(atob(xhr.headers['X-OpenPhotos-File']), (c) => c.charCodeAt(0))
    expect(JSON.parse(new TextDecoder().decode(bytes))).toEqual({
      fileName: 'Été 1.jpg',
      size: 10,
      mime: 'image/jpeg',
      sha256: 'ab',
      lastModified: 5,
      hints: { relativePath: 'a/Été 1.jpg' },
    })
    expect(await answer(200, { state: 'complete', assetId: 'a1', duplicate: false })).toEqual({ assetId: 'a1', duplicate: false, restored: false })
  })

  it('asks for a session where whole files are not taken, and passes other refusals on', async () => {
    const needs = { code: 'too_large_for_one_request' }
    await expect(sendWhole().answer(405, { detail: 'Method Not Allowed' })).rejects.toMatchObject(needs)
    await expect(sendWhole().answer(413, '')).rejects.toMatchObject(needs)
    await expect(sendWhole().answer(413, { detail: { code: 'file_too_large' } })).rejects.toMatchObject({ code: 'file_too_large' })
    await expect(sendWhole().answer(415, { detail: { code: 'unsupported_media_type' } })).rejects.toMatchObject({ status: 415 })
    await expect(sendWhole().answer(200, '<html>')).rejects.toMatchObject({ status: 502 })
  })
})

describe('detectServer', () => {
  beforeEach(() => void vi.stubEnv('VITE_OPENPHOTOS_UPLOADS', ''))
  const origin = (response: Response | Error) => (async () => {
    if (response instanceof Error) throw response
    return response
  }) as unknown as typeof fetch

  it('is true for a JSON health answer', async () => {
    expect(await detectServer(origin(json(200, { status: 'ok', version: '1' })))).toBe(true)
  })
  it('is false when the host answers with the app HTML, a 404 or a 503', async () => {
    expect(await detectServer(origin(new Response('<html>', { status: 200, headers: { 'Content-Type': 'text/html' } })))).toBe(false)
    expect(await detectServer(origin(new Response('no', { status: 404 })))).toBe(false)
    expect(await detectServer(origin(json(503, { status: 'down' })))).toBe(false)
  })
  it('tells a server that is starting from no server at all', async () => {
    const edge = (status: number, headers: Record<string, string> = {}) => origin(new Response(null, { status, headers }))
    expect(await probeServer(edge(503, { 'Retry-After': '10' }))).toEqual({ kind: 'starting', retryAfterMs: 10_000 })
    expect(await probeServer(edge(502))).toEqual({ kind: 'starting', retryAfterMs: undefined })
    expect(await probeServer(origin(json(503, { status: 'down' })))).toMatchObject({ kind: 'starting' })
    expect(await probeServer(edge(404))).toEqual({ kind: 'none' })
    expect(await probeServer(origin(new TypeError('x')))).toEqual({ kind: 'unreachable' })
  })
  it('takes only a missing path or the app itself for "no server"', async () => {
    const html = (status: number) => origin(new Response('<html>', { status, headers: { 'Content-Type': 'text/html' } }))
    expect(await probeServer(html(200))).toEqual({ kind: 'none' })
    expect(await probeServer(html(404))).toEqual({ kind: 'none' })
    expect(await probeServer(origin(json(404, { detail: 'Not Found' })))).toEqual({ kind: 'none' })
    for (const status of [500, 502, 503, 504, 520, 530]) expect(await probeServer(html(status))).toMatchObject({ kind: 'starting' })
    for (const status of [401, 403]) {
      expect(await probeServer(html(status))).toEqual({ kind: 'unreachable' })
      expect(await probeServer(origin(json(status, {})))).toEqual({ kind: 'unreachable' })
    }
  })
  it('is false when the request fails', async () => {
    expect(await detectServer(origin(new TypeError('x')))).toBe(false)
  })
})
