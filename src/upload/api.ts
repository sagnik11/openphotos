/**
 * The only place the upload client talks HTTP. It follows the contract in server/README.md ("Uploads", OP-023):
 *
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
import {
  AbortedError,
  TransportError,
  type CompleteResult,
  type CreateRequest,
  type CreateResult,
  type ServerUploadState,
  type SessionInfo,
  type UploadTransport,
} from './transport'

export const CSRF_HEADER = 'X-OpenPhotos-CSRF'
/** A part request with no progress for this long is treated as a dropped connection. */
export const PART_STALL_MS = 45_000

type Json = Record<string, unknown>

function retryAfterMs(value: string | null): number | undefined {
  if (!value) return undefined
  const seconds = Number(value)
  if (Number.isFinite(seconds)) return Math.max(0, seconds * 1000)
  const at = Date.parse(value)
  return Number.isNaN(at) ? undefined : Math.max(0, at - Date.now())
}

/** Builds the error for a non-2xx answer. Errors are `{"detail": {"code", "message", ...}}`. */
function httpError(status: number, body: unknown, retryAfter: string | null): TransportError {
  const detailValue = (body as Json | null)?.detail
  const detail: Json = detailValue && typeof detailValue === 'object' && !Array.isArray(detailValue) ? (detailValue as Json) : {}
  const message =
    typeof detail.message === 'string' ? detail.message : typeof detailValue === 'string' ? detailValue : undefined
  return new TransportError('http', {
    status,
    code: typeof detail.code === 'string' ? detail.code : undefined,
    message,
    retryAfterMs: retryAfterMs(retryAfter),
    detail,
  })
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

export function createHttpTransport(fetchImpl: typeof fetch = (...args) => fetch(...args)): UploadTransport {
  async function send(path: string, init: RequestInit & { signal?: AbortSignal }): Promise<{ status: number; body: Json }> {
    const method = init.method ?? 'GET'
    const headers: Record<string, string> = { Accept: 'application/json' }
    if (method !== 'GET') headers[CSRF_HEADER] = '1'
    if (init.body) headers['Content-Type'] = 'application/json'
    let response: Response
    try {
      response = await fetchImpl(path, { ...init, method, headers, credentials: 'same-origin' })
    } catch {
      if (init.signal?.aborted) throw new AbortedError()
      throw new TransportError('network')
    }
    const text = await response.text().catch(() => '')
    const body = parseJson(text)
    if (!response.ok) throw httpError(response.status, body, response.headers.get('Retry-After'))
    return { status: response.status, body: (body ?? {}) as Json }
  }

  return {
    async create(request: CreateRequest, { signal }): Promise<CreateResult> {
      const hints = request.relativePath ? { relativePath: request.relativePath } : undefined
      const { body } = await send('/api/uploads', {
        method: 'POST',
        signal,
        body: JSON.stringify({
          fileName: request.fileName,
          size: request.size,
          mime: request.mime || undefined,
          sha256: request.sha256,
          lastModified: request.lastModified,
          hints,
        }),
      })
      if (body.duplicate === true) return { duplicate: true, assetId: String(body.assetId) }
      return { duplicate: false, session: toSession(body.upload as Json) }
    },

    putPart(id, part, blob, { signal, onProgress }) {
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

        xhr.open('PUT', `/api/uploads/${encodeURIComponent(id)}/parts/${part}`)
        xhr.setRequestHeader(CSRF_HEADER, '1')
        xhr.setRequestHeader('Content-Type', 'application/octet-stream')
        xhr.setRequestHeader('Accept', 'application/json')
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
          const body = parseJson(xhr.responseText) as Json | null
          if (xhr.status >= 200 && xhr.status < 300) {
            onProgress(blob.size)
            resolve({ size: typeof body?.size === 'number' ? body.size : blob.size })
          } else {
            reject(httpError(xhr.status, body, xhr.getResponseHeader('Retry-After')))
          }
        }
        armStall()
        xhr.send(blob)
      })
    },

    async check(hashes, { signal }) {
      const { body } = await send('/api/uploads/check', { method: 'POST', signal, body: JSON.stringify({ sha256: hashes }) })
      return (body.known ?? {}) as Record<string, string>
    },

    async list({ signal }) {
      const response = await fetchImpl('/api/uploads', { credentials: 'same-origin', signal, headers: { Accept: 'application/json' } })
      if (!response.ok) throw httpError(response.status, parseJson(await response.text().catch(() => '')), null)
      const body = parseJson(await response.text().catch(() => ''))
      return Array.isArray(body) ? body.map((raw) => toSession(raw as Json)) : []
    },

    async status(id, { signal }) {
      const { body } = await send(`/api/uploads/${encodeURIComponent(id)}`, { signal })
      return toSession(body)
    },

    async complete(id, { signal }): Promise<CompleteResult> {
      const { status, body } = await send(`/api/uploads/${encodeURIComponent(id)}/complete`, { method: 'POST', signal })
      if (status === 202 || body.state === 'verifying') return { state: 'verifying' }
      return { state: 'complete', assetId: String(body.assetId), duplicate: body.duplicate === true }
    },

    async abort(id) {
      await send(`/api/uploads/${encodeURIComponent(id)}`, { method: 'DELETE' })
    },
  }
}

/**
 * Decides, once at startup, whether this deployment has an OpenPhotos server to upload to.
 *
 * `VITE_OPENPHOTOS_UPLOADS` (a build-time variable) can force the answer: `off` never uploads to a server (the
 * browser-only library stays in charge), `on` always does. Left unset, `GET /api/health` decides: a JSON answer
 * `{"status": "ok"}` means a server is there. A static host or `vite preview` answers that path with the app's
 * HTML (or a 404), which is not JSON, so the app stays in browser-only mode with no server to configure.
 */
export async function detectServer(fetchImpl: typeof fetch = (...args) => fetch(...args)): Promise<boolean> {
  const forced = import.meta.env.VITE_OPENPHOTOS_UPLOADS
  if (forced === 'off') return false
  if (forced === 'on') return true
  try {
    const response = await fetchImpl('/api/health', { credentials: 'same-origin', headers: { Accept: 'application/json' } })
    if (!response.ok || !(response.headers.get('Content-Type') ?? '').includes('json')) return false
    const body = (await response.json()) as Json
    return body.status === 'ok'
  } catch {
    return false
  }
}
