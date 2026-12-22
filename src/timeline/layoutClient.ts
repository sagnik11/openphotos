/**
 * The main thread's handle on the layout worker. It posts the index and options, and resolves each call with the
 * worker's `LayoutResult`; the main thread never lays anything out. Where no worker can be made (very old browsers,
 * jsdom) or the worker dies, the same engine runs in-process, fed again with what the worker had, so callers do not
 * notice.
 *
 * The worker script is a separate file bundled by Vite (`new URL(..., import.meta.url)`), served from the app's own
 * origin, so the CSP's `default-src 'self'` covers it: no blob: or data: worker.
 */
import type { LayoutOptions, LayoutResult, PatchOp } from './layout'
import { createLayoutHandler, type LayoutReply, type LayoutRequest } from './protocol'

type Pending = { resolve: (result: LayoutResult | null) => void; reject: (error: Error) => void }

export type WorkerFactory = () => Worker

export const defaultWorkerFactory: WorkerFactory = () =>
  new Worker(new URL('./layout.worker.ts', import.meta.url), { type: 'module', name: 'timeline-layout' })

export class TimelineLayoutClient {
  private worker: Worker | null = null
  private broken: boolean
  private inline: ReturnType<typeof createLayoutHandler> | null = null
  private nextId = 0
  private pending = new Map<number, Pending>()
  /** What the engine holds: the last load, the last options and the patches since; replayed after a worker crash. */
  private history: LayoutRequest[] = []
  private readonly factory: WorkerFactory | null

  constructor(factory: WorkerFactory | null = defaultWorkerFactory) {
    this.factory = factory
    this.broken = factory === null || typeof Worker === 'undefined'
  }

  /** Gives the engine the items (copies: the caller keeps its arrays). Resolves with a layout once options are set. */
  load(keys: Float64Array, aspects: Uint16Array, traits?: Uint8Array): Promise<LayoutResult | null> {
    return this.send({ id: 0, op: 'load', keys: keys.slice(), aspects: aspects.slice(), traits: traits?.slice() })
  }

  /** Lays everything out for a width, row height and mode. */
  layout(options: LayoutOptions): Promise<LayoutResult | null> {
    return this.send({ id: 0, op: 'layout', options: { ...options } })
  }

  /** Applies index patches; only the touched groups are laid out again (a full layout past `BULK_PATCH`). */
  patch(ops: PatchOp[]): Promise<LayoutResult | null> {
    return this.send({ id: 0, op: 'patch', ops: ops.map((o) => ({ ...o })) })
  }

  dispose() {
    this.worker?.terminate()
    this.worker = null
    this.failAll(new Error('disposed'))
    this.history = []
  }

  private record(request: LayoutRequest) {
    if (request.op === 'load') this.history = [request, ...this.history.filter((r) => r.op === 'layout').slice(-1)]
    else if (request.op === 'layout') this.history = [...this.history.filter((r) => r.op !== 'layout'), request]
    else this.history.push(request)
  }

  private send(request: LayoutRequest): Promise<LayoutResult | null> {
    request.id = ++this.nextId
    this.record(request)
    const worker = this.getWorker()
    if (!worker) return this.runInline(request)
    return new Promise((resolve, reject) => {
      this.pending.set(request.id, { resolve, reject })
      // Structured clone copies the arrays; the history keeps its own reference for a replay.
      worker.postMessage(request)
    })
  }

  private runInline(request: LayoutRequest): Promise<LayoutResult | null> {
    if (!this.inline) {
      this.inline = createLayoutHandler()
      for (const past of this.history) if (past !== request) this.inline(past)
    }
    const { reply } = this.inline(request)
    return reply.ok ? Promise.resolve(reply.result) : Promise.reject(new Error(reply.message))
  }

  private getWorker(): Worker | null {
    if (this.broken || !this.factory) return null
    if (this.worker) return this.worker
    try {
      const worker = this.factory()
      worker.onmessage = (event: MessageEvent<LayoutReply>) => {
        const reply = event.data
        const entry = this.pending.get(reply.id)
        if (!entry) return
        this.pending.delete(reply.id)
        if (reply.ok) entry.resolve(reply.result)
        else entry.reject(new Error(reply.message))
      }
      worker.onerror = (event) => {
        event.preventDefault?.()
        this.crashed()
      }
      this.worker = worker
      return worker
    } catch {
      this.broken = true
      return null
    }
  }

  /** The worker died: finish what it had in-process. */
  private crashed() {
    this.broken = true
    this.worker?.terminate()
    this.worker = null
    const waiting = [...this.pending.entries()].sort((a, b) => a[0] - b[0])
    this.pending.clear()
    const inFlight = new Set(waiting.map(([id]) => id))
    this.inline = createLayoutHandler()
    for (const past of this.history) {
      if (inFlight.has(past.id)) continue
      this.inline(past)
    }
    for (const [id, entry] of waiting) {
      const request = this.history.find((r) => r.id === id)
      if (!request) {
        entry.reject(new Error('layout worker failed'))
        continue
      }
      const { reply } = this.inline(request)
      if (reply.ok) entry.resolve(reply.result)
      else entry.reject(new Error(reply.message))
    }
  }

  private failAll(error: Error) {
    for (const entry of this.pending.values()) entry.reject(error)
    this.pending.clear()
  }
}
