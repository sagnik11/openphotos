/**
 * The only place the upload client talks HTTP. It follows the contract in server/README.md ("Uploads", OP-023):
 *
 *   PUT    /api/uploads/file             a small file as a whole; {fileName, ...} in a header    -> {assetId, duplicate}
 *   POST   /api/uploads                  {fileName, size, mime, sha256, lastModified, hints}  -> 201 | 200 duplicate
 *   PUT    /api/uploads/{id}/parts/{n}   raw bytes (n is 1-based)                              -> {partNumber, size, ...}
 *   GET    /api/uploads/{id}                                                                    -> Upload
 *   GET    /api/uploads                                                                         -> open Uploads (resume)
 *   POST   /api/uploads/check            {sha256: [hex...]}                                    -> {known: {hex: assetId}}
 *   POST   /api/uploads/{id}/complete                                                           -> 200 complete | 202 verifying
 *   DELETE /api/uploads/{id}                                                                    -> 204
 *
 * Unsafe requests carry `X-OpenPhotos-CSRF: 1`; everything is same-origin (the CSP allows `connect-src 'self'`).
 * Parts go through XMLHttpRequest because `fetch` reports no upload progress.
 */
import { ApiError, CSRF_HEADER, apiRequest, emitApiEvent, errorFromResponse, parseRetryAfter } from '../api/http'
import {
  AbortedError,
  NEEDS_SESSION,
  TransportError,
  type CompleteResult,
  type CreateRequest,
  type CreateResult,
  type RequestOptions,
  type ServerUploadState,
  type SessionInfo,
  type UploadTransport,
} from './transport'

export { CSRF_HEADER }
/** A part request with no progress for this long is treated as a dropped connection. */
export const PART_STALL_MS = 45_000

type Json = Record<string, unknown>

/** Maps a normalised API error onto the transport error the upload engine understands. */
function toTransportError(error: ApiError): TransportError {
  if (error.network) return new TransportError('network')
  return new TransportError('http', {
    status: error.status,
    code: error.code,
    message: error.message,
    retryAfterMs: error.retryAfterMs,
    detail: error.detail,
  })
}

/** Builds the error for a non-2xx answer. Errors are `{"detail": {"code", "message", ...}}`. */
function httpError(status: number, body: unknown, retryAfter: string | null): TransportError {
  const error = errorFromResponse(status, body, retryAfter)
  if (status === 401) emitApiEvent('unauthenticated')
  else if (status === 409 && error.code === 'setup_incomplete') emitApiEvent('setup-incomplete')
  return toTransportError(error)
}

const parseJson = (text: string): unknown => {
  try {
    return text ? JSON.parse(text) : null
  } catch {
    return null
  }
}

function toSession(raw: Json): SessionInfo {
  return {
    id: String(raw.id),
    state: raw.state as ServerUploadState,
    partSize: Number(raw.partSize),
    receivedParts: Array.isArray(raw.receivedParts) ? raw.receivedParts.map(Number) : [],
    expiresAt: typeof raw.expiresAt === 'string' ? raw.expiresAt : null,
    assetId: typeof raw.assetId === 'string' ? raw.assetId : null,
    duplicate: raw.duplicate === true,
    failure: typeof raw.failure === 'string' ? raw.failure : null,
  }
}

/** What `POST /api/uploads` takes. */
const toJson = (request: CreateRequest) =>
  JSON.stringify({
    fileName: request.fileName,
    size: request.size,
    mime: request.mime || undefined,
    sha256: request.sha256,
    lastModified: request.lastModified,
    hints: request.relativePath ? { relativePath: request.relativePath } : undefined,
  })

/** A header holds ASCII only, and names may have any letter. */
function toBase64(text: string): string {
  let bytes = ''
  for (const byte of new TextEncoder().encode(text)) bytes += String.fromCharCode(byte)
  return btoa(bytes)
}

type Sending = RequestOptions & { onProgress: (loaded: number) => void }

/** PUTs a body and reports its progress, which `fetch` cannot. Resolves with the JSON of a 2xx answer. */
function putBody(path: string, body: Blob, headers: Record<string, string>, { signal, onProgress }: Sending): Promise<Json | null> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    let stall: ReturnType<typeof setTimeout> | undefined
    const finish = () => {
      clearTimeout(stall)
      signal.removeEventListener('abort', onAbort)
    }
    const armStall = () => {
      clearTimeout(stall)
      stall = setTimeout(() => {
        finish()
        xhr.abort()
        reject(new TransportError('network', { message: 'upload stalled' }))
      }, PART_STALL_MS)
    }
    const onAbort = () => {
      finish()
      xhr.abort()
      reject(new AbortedError())
    }
    if (signal.aborted) return reject(new AbortedError())
    signal.addEventListener('abort', onAbort, { once: true })

    xhr.open('PUT', path)
    xhr.setRequestHeader(CSRF_HEADER, '1')
    xhr.setRequestHeader('Content-Type', 'application/octet-stream')
    xhr.setRequestHeader('Accept', 'application/json')
    for (const [name, value] of Object.entries(headers)) xhr.setRequestHeader(name, value)
    xhr.responseType = 'text'
    xhr.upload.onprogress = (event) => {
      armStall()
      onProgress(event.loaded)
    }
    xhr.onerror = () => {
      finish()
      reject(new TransportError('network'))
    }
    xhr.ontimeout = xhr.onerror
    xhr.onload = () => {
      finish()
      const answer = parseJson(xhr.responseText) as Json | null
      if (xhr.status >= 200 && xhr.status < 300) {
        onProgress(body.size)
        resolve(answer)
      } else {
        reject(httpError(xhr.status, answer, xhr.getResponseHeader('Retry-After')))
      }
    }
    armStall()
    xhr.send(body)
  })
}

export function createHttpTransport(fetchImpl: typeof fetch = (...args) => fetch(...args)): UploadTransport {
  async function send(path: string, init: RequestInit & { signal?: AbortSignal }): Promise<{ status: number; body: Json }> {
    try {
      const response = await apiRequest<Json | null>(path, {
        method: init.method,
        body: init.body ?? undefined,
        headers: init.body ? { 'Content-Type': 'application/json' } : undefined,
        signal: init.signal,
        fetchImpl: fetchImpl,
      })
      return { status: response.status, body: response.data ?? {} }
    } catch (error) {
      if (init.signal?.aborted) throw new AbortedError()
      throw error instanceof ApiError ? toTransportError(error) : error
    }
  }

  return {
    async create(request: CreateRequest, { signal }): Promise<CreateResult> {
      const { body } = await send('/api/uploads', { method: 'POST', signal, body: toJson(request) })
      if (body.duplicate === true) return { duplicate: true, assetId: String(body.assetId), restored: body.restored === true }
      return { duplicate: false, session: toSession(body.upload as Json) }
    },

    async putPart(id, part, blob, options) {
      const answer = await putBody(`/api/uploads/${encodeURIComponent(id)}/parts/${part}`, blob, {}, options)
      return { size: typeof answer?.size === 'number' ? answer.size : blob.size }
    },

    async sendWhole(request, blob, options) {
      try {
        const answer = await putBody('/api/uploads/file', blob, { 'X-OpenPhotos-File': toBase64(toJson(request)) }, options)
        // Something else than the server answered (a proxy's page, say): do not take the file for stored.
        if (typeof answer?.assetId !== 'string') throw new TransportError('http', { status: 502 })
        return { assetId: answer.assetId, duplicate: answer.duplicate === true, restored: answer.restored === true }
      } catch (error) {
        // An older server does not know the address, and a proxy with an older configuration stops the body.
        const unknown =
          error instanceof TransportError && ([404, 405].includes(error.status) || (error.status === 413 && error.code !== 'file_too_large'))
        throw unknown ? new TransportError('http', { status: error.status, code: NEEDS_SESSION }) : error
      }
    },

    async check(hashes, { signal }) {
      const { body } = await send('/api/uploads/check', { method: 'POST', signal, body: JSON.stringify({ sha256: hashes }) })
      return (body.known ?? {}) as Record<string, string>
    },

    async list({ signal }) {
      const { body } = await send('/api/uploads', { signal })
      return Array.isArray(body) ? body.map((raw) => toSession(raw as Json)) : []
    },

    async status(id, { signal }) {
      const { body } = await send(`/api/uploads/${encodeURIComponent(id)}`, { signal })
      return toSession(body)
    },

    async complete(id, { signal }): Promise<CompleteResult> {
      const { status, body } = await send(`/api/uploads/${encodeURIComponent(id)}/complete`, { method: 'POST', signal })
      if (status === 202 || body.state === 'verifying') return { state: 'verifying' }
      return { state: 'complete', assetId: String(body.assetId), duplicate: body.duplicate === true, restored: body.restored === true }
    },

    async abort(id) {
      await send(`/api/uploads/${encodeURIComponent(id)}`, { method: 'DELETE' })
    },
  }
}


/** This build never uses a server, so there is nothing to find out. */
export const serverForcedOff = () => import.meta.env.VITE_OPENPHOTOS_UPLOADS === 'off'

/** What `GET /api/health` says about the deployment. */
export type ServerProbe =
  | { kind: 'none' }
  | { kind: 'ok' }
  /** The server is there but refuses to run (missing or wrong master key); `message` says why (server/README.md, "Startup checks"). */
  | { kind: 'key_error'; code?: string; message?: string }
  /** Something answered for the server (a proxy, the edge) but the server itself did not: most likely it is starting. */
  | { kind: 'starting'; retryAfterMs?: number }
  /** No answer at all. That says nothing about whether there is a server. */
  | { kind: 'unreachable' }

/** What a host without a server says to `/api/health`, besides the app's own HTML. */
const NO_SUCH_PATH = new Set([404, 405, 410])

/**
 * Decides, once at startup, whether this deployment has an OpenPhotos server behind it.
 *
 * `VITE_OPENPHOTOS_UPLOADS` (a build-time variable) can force the answer: `off` never uses a server (the
 * browser-only library stays in charge), `on` always does. Left unset, `GET /api/health` decides: a JSON answer
 * `{"status": "ok"}` means a server is there (`{"status": "key_error"}` with 503 means it is there but refusing
 * to run). A static host answers that path with the app's HTML or a 404, and so do `npm run dev` and `npm run preview`
 * when nothing listens on the server's port (vite.config.ts): the app stays in browser-only mode with no server to
 * configure. Only such an answer means "no server", because browser-only mode looks like an empty library to someone
 * whose photos are on a server. A server that sleeps when idle answers through its proxy with an empty 502 or 503
 * while it starts; no answer, or a refusal by something in front of the server (a 403, say), proves nothing.
 */
export async function probeServer(fetchImpl: typeof fetch = (...args) => fetch(...args)): Promise<ServerProbe> {
  const forced = import.meta.env.VITE_OPENPHOTOS_UPLOADS
  if (forced === 'off') return { kind: 'none' }
  if (forced === 'on') return { kind: 'ok' }
  try {
    const response = await fetchImpl('/api/health', { credentials: 'same-origin', headers: { Accept: 'application/json' } })
    if (!(response.headers.get('Content-Type') ?? '').includes('json')) {
      if (response.status >= 500 || response.status === 429) {
        return { kind: 'starting', retryAfterMs: parseRetryAfter(response.headers.get('Retry-After')) }
      }
      return response.ok || NO_SUCH_PATH.has(response.status) ? { kind: 'none' } : { kind: 'unreachable' }
    }
    const body = (await response.json()) as Json
    if (response.ok && body.status === 'ok') return { kind: 'ok' }
    if (body.status === 'key_error') {
      return {
        kind: 'key_error',
        code: typeof body.code === 'string' ? body.code : undefined,
        message: typeof body.message === 'string' ? body.message : undefined,
      }
    }
    if (response.status >= 500) return { kind: 'starting', retryAfterMs: parseRetryAfter(response.headers.get('Retry-After')) }
    return response.ok || NO_SUCH_PATH.has(response.status) ? { kind: 'none' } : { kind: 'unreachable' }
  } catch {
    return { kind: 'unreachable' }
  }
}

/** True when there is a working server to upload to. */
export async function detectServer(fetchImpl: typeof fetch = (...args) => fetch(...args)): Promise<boolean> {
  return (await probeServer(fetchImpl)).kind === 'ok'
}
