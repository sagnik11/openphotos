import { hashBlob, type HashResult } from './hashCore'
import type { HashReply, HashRequest } from './hash.worker'

export type { HashResult }

/** Hashes files off the main thread. The engine only sees this interface. */
export interface Hasher {
  hash(file: File, options: { signal: AbortSignal; wantSha: boolean }): Promise<HashResult>
}

const abortError = () => new DOMException('aborted', 'AbortError')

/**
 * Hashes in a Web Worker so a multi-gigabyte video does not freeze the page. If a worker cannot be created
 * (an old browser, a test environment) or dies, hashing runs on the main thread with the same code.
 */
export function createWorkerHasher(): Hasher {
  let worker: Worker | null = null
  let broken = typeof Worker === 'undefined'
  let nextId = 0
  const pending = new Map<number, { resolve: (r: HashResult) => void; reject: (e: unknown) => void }>()

  function failAll(error: unknown) {
    for (const entry of pending.values()) entry.reject(error)
    pending.clear()
  }

  function getWorker(): Worker | null {
    if (broken) return null
    if (worker) return worker
    try {
      const created = new Worker(new URL('./hash.worker.ts', import.meta.url), { type: 'module' })
      created.onmessage = (event: MessageEvent<HashReply>) => {
        const reply = event.data
        const entry = pending.get(reply.id)
        if (!entry) return
        pending.delete(reply.id)
        if (reply.type === 'result') entry.resolve({ sha256: reply.sha256, fingerprint: reply.fingerprint })
        else entry.reject(reply.aborted ? abortError() : new Error(reply.message))
      }
      created.onerror = () => {
        broken = true
        worker = null
        created.terminate()
        failAll(new Error('hash worker failed'))
      }
      worker = created
      return created
    } catch {
      broken = true
      return null
    }
  }

  async function viaWorker(w: Worker, file: File, wantSha: boolean, signal: AbortSignal): Promise<HashResult> {
    const id = ++nextId
    return new Promise<HashResult>((resolve, reject) => {
      pending.set(id, { resolve, reject })
      signal.addEventListener(
        'abort',
        () => {
          w.postMessage({ type: 'abort', id } satisfies HashRequest)
          // Settle at once: the worker may be mid-way through a `subtle.digest` it cannot interrupt.
          if (pending.delete(id)) reject(abortError())
        },
        { once: true },
      )
      w.postMessage({ type: 'hash', id, file, wantSha } satisfies HashRequest)
    })
  }

  return {
    async hash(file, { signal, wantSha }) {
      if (signal.aborted) throw abortError()
      const w = getWorker()
      if (w) {
        try {
          return await viaWorker(w, file, wantSha, signal)
        } catch (error) {
          if (signal.aborted || (error instanceof DOMException && error.name === 'AbortError')) throw abortError()
          // The worker failed: fall through to the main thread.
        }
      }
      return hashBlob(file, { wantSha, signal })
    },
  }
}
