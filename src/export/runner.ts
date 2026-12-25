import { browserStorage } from '../browserStorage'
import { isApiError } from '../api/http'
import { transferActivity } from './activity'
import { exportApi, type ExportApi, type ExportPlan, type ExportScope, type Problem } from './api'
import { isFinal, pause, reasonOf, SaveError, saveToFolder, saveWithBrowser, type FailureReason } from './savers'

/**
 * Downloads the parts of one export, one after another, and remembers how each went.
 *
 * It lives outside the page, so the downloads go on while the user looks at something else, and its state is kept in
 * `localStorage` per user, so a reload still says which parts are done. A part is `done` only when it was saved whole
 * (folder) or sent whole (browser); anything else is said as it is.
 */
export type PartStatus = 'todo' | 'active' | 'retrying' | 'done' | 'failed' | 'unsure' | 'empty'

export type PartState = {
  status: PartStatus
  received: number
  /** Bytes of the archive, once a link was made for it (sidecars included). */
  total: number
  /** Why it failed; `interrupted`: the page was closed or the user stopped it. */
  reason?: FailureReason | 'interrupted' | 'changed'
  problem?: Problem
  /** Damaged photos the user chose to go without. */
  leaveOut: string[]
  fileName?: string
}

export type Method = 'folder' | 'browser'

export type ExportRun = {
  scope: ExportScope
  plan: ExportPlan
  parts: PartState[]
  method: Method
  /** Whether the names of people are written into the files. */
  people?: boolean
  /** Whether the text in photos is. */
  text?: boolean
}

export type RunnerSnapshot = {
  run: ExportRun | null
  running: boolean
  /** Bytes per second over the last while, when known. */
  speed: number | null
}

export type RunnerDeps = {
  api?: ExportApi
  storage?: Pick<Storage, 'getItem' | 'setItem' | 'removeItem'> | null
  /** Waits before each automatic new try of a part. */
  retryMs?: number[]
  toFolder?: typeof saveToFolder
  withBrowser?: typeof saveWithBrowser
  online?: () => boolean
}

const RETRY_MS = [2_000, 10_000, 30_000]
const fresh = (): PartState => ({ status: 'todo', received: 0, total: 0, leaveOut: [] })

export class ExportRunner {
  private readonly key: string
  private readonly deps: Required<RunnerDeps>
  private readonly listeners = new Set<() => void>()
  private snapshot: RunnerSnapshot
  private folder: FileSystemDirectoryHandle | null = null
  /** File names this run wrote into `folder`, by part: only those may be replaced. */
  private written = new Map<number, string>()
  private abort: AbortController | null = null
  private meter = { at: 0, bytes: 0 }

  constructor(userId: string, deps: RunnerDeps = {}) {
    this.key = `openphotos.export.${userId}`
    this.deps = {
      api: exportApi,
      storage: browserStorage(),
      retryMs: RETRY_MS,
      toFolder: saveToFolder,
      withBrowser: saveWithBrowser,
      online: () => navigator.onLine,
      ...deps,
    }
    this.snapshot = { run: this.restore(), running: false, speed: null }
  }

  getSnapshot = () => this.snapshot
  subscribe = (listener: () => void) => {
    this.listeners.add(listener)
    return () => void this.listeners.delete(listener)
  }

  /** Whether the parts still to come have somewhere to go (a picked folder is forgotten by a reload). */
  get needsFolder() {
    return this.snapshot.run?.method === 'folder' && this.folder === null
  }

  /** Starts a new export and downloads all its parts. */
  begin(scope: ExportScope, plan: ExportPlan, folder: FileSystemDirectoryHandle | null, { people = false, text = false } = {}) {
    if (this.snapshot.running) return
    this.written.clear()
    this.folder = folder
    this.set({ run: { scope, plan, parts: plan.parts.map(fresh), method: folder ? 'folder' : 'browser', people, text } })
    void this.download()
  }

  useFolder(folder: FileSystemDirectoryHandle) {
    this.written.clear()
    this.folder = folder
  }

  /** Downloads these parts (by number), or every part that is not done. */
  async download(numbers?: number[]) {
    const { run, running } = this.snapshot
    if (!run || running || this.needsFolder) return
    const wanted = run.parts.flatMap((p, i) => {
      const chosen = numbers ? numbers.includes(i + 1) : p.status !== 'done' && p.status !== 'empty'
      return chosen ? [i] : []
    })
    if (!wanted.length) return
    const abort = new AbortController()
    this.abort = abort
    this.meter = { at: Date.now(), bytes: 0 }
    const parts = run.parts.map((p, i) => (wanted.includes(i) ? { ...fresh(), leaveOut: p.leaveOut } : p))
    this.set({ run: { ...run, parts }, running: true, speed: null })
    transferActivity.set('export', true)
    try {
      for (const index of wanted) {
        const goOn = await this.part(index, abort.signal)
        if (!goOn || abort.signal.aborted) break
      }
    } finally {
      this.abort = null
      transferActivity.set('export', false)
      this.set({ running: false, speed: null })
    }
  }

  /** Downloads a part again without the photos that broke it. */
  withoutProblem(number: number) {
    const part = this.snapshot.run?.parts[number - 1]
    if (!part?.problem) return
    this.patch(number - 1, { leaveOut: [...part.leaveOut, part.problem.assetId] })
    void this.download([number])
  }

  stop() {
    this.abort?.abort()
  }

  /** Forgets the export (what was downloaded stays where it is). */
  discard() {
    this.stop()
    this.folder = null
    this.written.clear()
    this.set({ run: null })
  }

  /** Whether to go on with the next part. */
  private async part(index: number, signal: AbortSignal): Promise<boolean> {
    for (let attempt = 0; ; attempt++) {
      try {
        await this.attempt(index, signal)
        return true
      } catch (error) {
        const run = this.snapshot.run
        if (!run) return false
        if (signal.aborted) {
          // The browser goes on with a download it was given; only a folder download really stops.
          const status = run.method === 'browser' && run.parts[index]!.total > 0 ? 'unsure' : 'todo'
          this.patch(index, { status, reason: 'interrupted' })
          return false
        }
        if (isApiError(error) && error.status === 404 && error.code === 'not_found') {
          this.patch(index, { status: 'empty' })
          return true
        }
        if (isApiError(error) && error.code === 'export_changed') {
          this.patch(index, { status: 'failed', reason: 'changed' })
          return true
        }
        const reason = reasonOf(error)
        const delay = this.deps.retryMs[attempt]
        // The browser keeps the broken file of a failed download, so it is not made to collect several of them.
        const handed = run.method === 'browser' && run.parts[index]!.total > 0
        if (isFinal(reason) || handed || delay === undefined) {
          const problem = error instanceof SaveError ? (error.problem ?? undefined) : undefined
          this.patch(index, { status: 'failed', reason, problem })
          // A full disk or a lost permission stops every part after it as well.
          return !['disk', 'permission', 'session', 'not-started'].includes(reason)
        }
        this.patch(index, { status: 'retrying', reason, received: 0 })
        try {
          await pause(delay, signal)
          while (!this.deps.online()) await pause(1000, signal)
        } catch {
          this.patch(index, { status: 'todo', reason: 'interrupted' })
          return false
        }
      }
    }
  }

  private async attempt(index: number, signal: AbortSignal) {
    const { api, toFolder, withBrowser } = this.deps
    const run = this.snapshot.run!
    const { leaveOut } = run.parts[index]!
    this.patch(index, { status: 'active', received: 0, total: 0, reason: undefined, problem: undefined })
    const link = await api.link(run.scope, run.plan, run.plan.parts[index]!, { leaveOut, people: run.people === true, text: run.text === true }, signal)
    signal.throwIfAborted()
    this.patch(index, { total: link.bytes, fileName: link.fileName })
    let last = 0
    const onBytes = (received: number) => {
      this.meter.bytes += Math.max(0, received - last)
      last = received
      this.received(index, received)
    }
    if (run.method === 'browser') {
      const result = await withBrowser(link, api, { signal, onBytes })
      this.patch(index, { status: result === 'sent' ? 'done' : 'unsure', received: result === 'sent' ? link.bytes : last })
      return
    }
    const fileName = await toFolder(this.folder!, link, api, { signal, onBytes, replaces: this.written.get(index) })
    this.written.set(index, fileName)
    this.patch(index, { status: 'done', received: link.bytes, fileName })
  }

  // --- State ---------------------------------------------------------------------------------------------------

  private shownAt = 0

  /** Byte progress: told to the page a few times a second, and never written to storage. */
  private received(index: number, received: number) {
    const now = Date.now()
    if (now - this.shownAt < 200) return
    this.shownAt = now
    const run = this.snapshot.run
    if (!run) return
    const elapsed = (now - this.meter.at) / 1000
    const speed = elapsed > 3 && this.meter.bytes > 0 ? this.meter.bytes / elapsed : null
    this.snapshot = { ...this.snapshot, speed, run: { ...run, parts: run.parts.map((p, i) => (i === index ? { ...p, received } : p)) } }
    this.tell()
  }

  private patch(index: number, change: Partial<PartState>) {
    const run = this.snapshot.run
    if (!run) return
    this.set({ run: { ...run, parts: run.parts.map((p, i) => (i === index ? { ...p, ...change } : p)) } })
  }

  private set(change: Partial<RunnerSnapshot>) {
    this.snapshot = { ...this.snapshot, ...change }
    try {
      if (this.snapshot.run) this.deps.storage?.setItem(this.key, JSON.stringify(this.snapshot.run))
      else this.deps.storage?.removeItem(this.key)
    } catch {
      // Private browsing or a full storage: the export works, but a reload forgets it.
    }
    this.tell()
  }

  private tell() {
    for (const listener of [...this.listeners]) listener()
  }

  private restore(): ExportRun | null {
    try {
      const run = JSON.parse(this.deps.storage?.getItem(this.key) ?? 'null') as ExportRun | null
      if (!run || !Array.isArray(run.parts) || run.parts.length !== run.plan.parts.length) return null
      const parts = run.parts.map((p): PartState => {
        if (p.status !== 'active' && p.status !== 'retrying') return p
        return { ...p, status: run.method === 'browser' && p.total > 0 ? 'unsure' : 'todo', reason: 'interrupted', received: 0 }
      })
      return { ...run, parts }
    } catch {
      return null
    }
  }
}

let current: { userId: string; runner: ExportRunner } | null = null

/** The signed-in user's runner. Someone else signing in stops the previous one. */
export function exportRunner(userId: string): ExportRunner {
  if (current?.userId !== userId) {
    current?.runner.stop()
    current = { userId, runner: new ExportRunner(userId) }
  }
  return current.runner
}
