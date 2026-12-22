import { hashBlob, type HashResult } from './hashCore'
import type { HashReply, HashRequest } from './hash.worker'

export type { HashResult }

export type HashOptions = {
  signal: AbortSignal
  wantSha: boolean
  /**
   * Nothing waits for this hash (a large file that is already being sent): it runs in a worker of its own, at half
   * speed. Without workers it is left out (`sha256: null`), so that it never freezes the page.
   */
  background?: boolean
}

/** Hashes files off the main thread. The engine only sees this interface. */
export interface Hasher {
  hash(file: File, options: HashOptions): Promise<HashResult>
}

const abortError = () => new DOMException('aborted', 'AbortError')

/** One hash worker, started on first use. `run` answers null when there is none to be had. */
function createLane() {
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

  return function run(file: File, wantSha: boolean, gentle: boolean, signal: AbortSignal): Promise<HashResult> | null {
    const w = getWorker()
    if (!w) return null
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
      w.postMessage({ type: 'hash', id, file, wantSha, gentle } satisfies HashRequest)
    })
  }
}

/**
 * Hashes in Web Workers so a multi-gigabyte video does not freeze the page. If a worker cannot be created
 * (an old browser, a test environment) or dies, hashing runs on the main thread with the same code.
 */
export function createWorkerHasher(): Hasher {
  const front = createLane()
  const back = createLane()

  return {
    async hash(file, { signal, wantSha, background = false }) {
      if (signal.aborted) throw abortError()
      const running = (background ? back : front)(file, wantSha, background, signal)
      if (running) {
        try {
          return await running
        } catch (error) {
          if (background || signal.aborted || (error instanceof DOMException && error.name === 'AbortError')) throw error
          // The worker failed, or could not read the file: on the main thread the error says which.
        }
      }
      return hashBlob(file, { wantSha: wantSha && !background, signal })
    },
  }
}
