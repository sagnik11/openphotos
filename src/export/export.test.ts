import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api/http'
import type { ExportApi, ExportPlan, PartLink, Progress } from './api'
import { ExportRunner, type RunnerDeps } from './runner'
import { SaveError, saveToFolder, saveWithBrowser } from './savers'

const notFound = () => new DOMException('no such file', 'NotFoundError')

/** A folder that behaves like Chromium's: a file changes only when its writer is closed. */
class FakeFolder {
  files = new Map<string, number[]>()
  failWrite: DOMException | null = null
  async getFileHandle(name: string, options?: { create?: boolean }) {
    if (!this.files.has(name)) {
      if (!options?.create) throw notFound()
      this.files.set(name, [])
    }
    return {
      createWritable: async () => {
        const written: number[] = []
        return {
          write: async (chunk: Uint8Array) => {
            if (this.failWrite) throw this.failWrite
            written.push(...chunk)
          },
          close: async () => void this.files.set(name, written),
          abort: async () => {},
        }
      },
    }
  }
  async removeEntry(name: string) {
    if (!this.files.delete(name)) throw notFound()
  }
}
const handle = (folder: FakeFolder) => folder as unknown as FileSystemDirectoryHandle

const link = (over: Partial<PartLink> = {}): PartLink => ({ url: '/api/exports/tok?part=1', expiresAt: '', fileName: 'x.zip', files: 1, bytes: 6, ...over })
const progress = (over: Partial<Progress> = {}): Progress => ({ state: 'sent', sent: 6, total: 6, problem: null, ...over })
const api = (over: Partial<ExportApi> = {}): ExportApi => ({
  plan: vi.fn(),
  link: vi.fn(async () => link()),
  progress: vi.fn(async () => progress()),
  ...over,
})
const options = () => ({ signal: new AbortController().signal, onBytes: vi.fn() })

/** `fetch` answers with these chunks; `null` breaks the connection. */
function serve(...chunks: (number[] | null)[]) {
  vi.spyOn(globalThis, 'fetch').mockImplementation(async () => {
    const left = [...chunks]
    const body = new ReadableStream<Uint8Array>({
      pull(controller) {
        const next = left.shift()
        if (next === undefined) controller.close()
        else if (next === null) controller.error(new TypeError('network error'))
        else controller.enqueue(new Uint8Array(next))
      },
    })
    return new Response(body)
  })
}

afterEach(() => {
  vi.restoreAllMocks()
  vi.useRealTimers()
  localStorage.clear()
})

describe('saving into a folder', () => {
  it('writes the part and reports the bytes', async () => {
    serve([1, 2, 3], [4, 5, 6])
    const folder = new FakeFolder()
    const o = options()
    expect(await saveToFolder(handle(folder), link(), api(), o)).toBe('x.zip')
    expect(folder.files.get('x.zip')).toEqual([1, 2, 3, 4, 5, 6])
    expect(o.onBytes.mock.calls).toEqual([[3], [6]])
  })

  it('never writes over a file that was there before', async () => {
    serve([1, 2, 3, 4, 5, 6])
    const folder = new FakeFolder()
    folder.files.set('x.zip', [9])
    expect(await saveToFolder(handle(folder), link(), api(), options())).toBe('x (2).zip')
    expect(folder.files.get('x.zip')).toEqual([9])
  })

  it.each([
    ['a broken connection', [[1, 2, 3], null]],
    ['an archive that ends early', [[1, 2, 3]]],
  ])('leaves nothing behind after %s', async (_name, chunks) => {
    serve(...(chunks as (number[] | null)[]))
    const folder = new FakeFolder()
    await expect(saveToFolder(handle(folder), link(), api(), options())).rejects.toMatchObject({ reason: 'network' })
    expect(folder.files.size).toBe(0)
  })

  it('keeps the copy of a part that is being replaced until the new one is whole', async () => {
    serve([1, 2, 3], null)
    const folder = new FakeFolder()
    folder.files.set('x.zip', [7, 7])
    await expect(saveToFolder(handle(folder), link(), api(), { ...options(), replaces: 'x.zip' })).rejects.toThrow()
    expect(folder.files.get('x.zip')).toEqual([7, 7])
  })

  it('says which photo broke the part', async () => {
    serve([1], null)
    const problem = { assetId: 'a1', fileName: 'bad.jpg' }
    const server = api({ progress: vi.fn(async () => progress({ state: 'stopped', problem })) })
    await expect(saveToFolder(handle(new FakeFolder()), link(), server, options())).rejects.toMatchObject({ reason: 'file', problem })
  })

  it('tells a full disk from a folder it may not write to', async () => {
    serve([1, 2, 3, 4, 5, 6])
    const folder = new FakeFolder()
    folder.failWrite = new DOMException('full', 'QuotaExceededError')
    await expect(saveToFolder(handle(folder), link(), api(), options())).rejects.toMatchObject({ reason: 'disk' })
    folder.failWrite = new DOMException('no', 'NotAllowedError')
    await expect(saveToFolder(handle(folder), link(), api(), options())).rejects.toMatchObject({ reason: 'permission' })
    expect(folder.files.size).toBe(0)
  })

  it('gives up on a connection that says nothing any more', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (_url, init) => {
      const body = new ReadableStream<Uint8Array>({
        start: (controller) => init!.signal!.addEventListener('abort', () => controller.error(new DOMException('', 'AbortError'))),
      })
      return new Response(body)
    })
    const saving = saveToFolder(handle(new FakeFolder()), link(), api(), { ...options(), stallMs: 20 })
    await expect(saving).rejects.toMatchObject({ reason: 'network' })
  })
})

describe('handing a part to the browser', () => {
  const run = async (states: (Progress | Error)[]) => {
    vi.useFakeTimers()
    const trigger = vi.fn()
    const server = api({
      progress: vi.fn(async () => {
        const next = states.length > 1 ? states.shift()! : states[0]!
        if (next instanceof Error) throw next
        return next
      }),
    })
    const result = saveWithBrowser(link(), server, options(), trigger).catch((e: unknown) => e)
    await vi.advanceTimersByTimeAsync(200_000)
    expect(trigger).toHaveBeenCalledExactlyOnceWith('/api/exports/tok?part=1')
    return result
  }

  it('is sent when the server sent all of it', async () => {
    expect(await run([progress({ state: 'waiting', sent: 0 }), progress({ state: 'sending', sent: 3 }), progress()])).toBe('sent')
  })
  it('is unsure when the server forgot', async () => {
    expect(await run([progress({ state: 'sending', sent: 3 }), new ApiError({ status: 404, code: 'not_found' })])).toBe('unsure')
  })
  it('fails when the connection broke and stays broken', async () => {
    expect(await run([progress({ state: 'stopped', sent: 3 })])).toMatchObject({ reason: 'network' })
  })
  it('fails when the browser never asked for it', async () => {
    expect(await run([progress({ state: 'waiting', sent: 0 })])).toMatchObject({ reason: 'not-started' })
  })
})

const plan = (parts: number): ExportPlan => ({
  exportId: 'e1',
  started: '2026-12-22',
  parts: Array.from({ length: parts }, (_, i) => ({ part: i + 1, firstId: `f${i}`, lastId: `l${i}`, files: 1, bytes: 6 })),
  files: parts,
  bytes: 6 * parts,
  albums: 0,
  leftOut: 0,
  missing: 0,
})

describe('a run of parts', () => {
  const start = (parts: number, deps: RunnerDeps) => {
    const runner = new ExportRunner('u1', { retryMs: [1, 1], ...deps })
    runner.begin({ kind: 'library' }, plan(parts), handle(new FakeFolder()))
    return runner
  }
  const idle = (runner: ExportRunner) => vi.waitFor(() => expect(runner.getSnapshot().running).toBe(false))
  const statuses = (runner: ExportRunner) => runner.getSnapshot().run!.parts.map((p) => p.status)

  it('downloads one part after another, each with its own link', async () => {
    let active = 0
    const toFolder = vi.fn(async () => {
      expect(++active).toBe(1)
      await Promise.resolve()
      active--
      return 'x.zip'
    })
    const server = api()
    const runner = start(3, { api: server, toFolder })
    await idle(runner)
    expect(statuses(runner)).toEqual(['done', 'done', 'done'])
    expect(vi.mocked(server.link).mock.calls.map((c) => c[2].part)).toEqual([1, 2, 3])
  })

  it('asks for the names of people and the text in photos only when the user has ticked it, also after a reload', async () => {
    const server = api()
    const toFolder = vi.fn(async (_f: unknown, l: PartLink) => l.fileName)
    await idle(start(1, { api: server, toFolder }))
    const storage = new Map<string, string>()
    const kept = {
      getItem: (key: string) => storage.get(key) ?? null,
      setItem: (key: string, value: string) => void storage.set(key, value),
      removeItem: (key: string) => void storage.delete(key),
    }
    const runner = new ExportRunner('names', { api: server, toFolder, storage: kept })
    runner.begin({ kind: 'library' }, plan(1), handle(new FakeFolder()), { people: true })
    await idle(runner)
    const reloaded = new ExportRunner('names', { api: server, toFolder, storage: kept })
    reloaded.useFolder(handle(new FakeFolder()))
    await reloaded.download([1])
    reloaded.begin({ kind: 'library' }, plan(1), handle(new FakeFolder()), { text: true })
    await idle(reloaded)
    const asked = vi.mocked(server.link).mock.calls.map((c) => c[3])
    expect(asked.map((c) => c.people)).toEqual([false, true, true, false])
    expect(asked.map((c) => c.text)).toEqual([false, false, false, true])
  })

  it('tries a broken part again, then goes on; only the failed one is downloaded later', async () => {
    const failures = [new SaveError('network'), new SaveError('network'), new SaveError('network')]
    const seen: number[] = []
    const server = api({ link: vi.fn(async (_s, _p, part) => (seen.push(part.part), link({ fileName: `${part.part}.zip` }))) })
    const toFolder = vi.fn(async (_f, l: PartLink) => {
      if (l.fileName === '1.zip' && failures.length) throw failures.pop()!
      return l.fileName
    })
    const runner = start(2, { api: server, toFolder })
    await idle(runner)
    expect(seen).toEqual([1, 1, 1, 2])
    expect(statuses(runner)).toEqual(['failed', 'done'])
    expect(runner.getSnapshot().run!.parts[0]).toMatchObject({ reason: 'network' })
    await runner.download()
    expect(seen).toEqual([1, 1, 1, 2, 1])
    expect(statuses(runner)).toEqual(['done', 'done'])
  })

  it('stops at a full disk', async () => {
    const toFolder = vi.fn(async () => {
      throw new SaveError('disk')
    })
    const runner = start(3, { api: api(), toFolder })
    await idle(runner)
    expect(statuses(runner)).toEqual(['failed', 'todo', 'todo'])
    expect(toFolder).toHaveBeenCalledOnce()
  })

  it('leaves a damaged photo out when asked to', async () => {
    const server = api()
    const toFolder = vi.fn(async () => {
      if (vi.mocked(server.link).mock.lastCall![3].leaveOut.length === 0) throw new SaveError('file', { assetId: 'a1', fileName: 'bad.jpg' })
      return 'x.zip'
    })
    const runner = start(1, { api: server, toFolder })
    await idle(runner)
    expect(toFolder).toHaveBeenCalledOnce() // trying the same again cannot help
    runner.withoutProblem(1)
    await vi.waitFor(() => expect(statuses(runner)).toEqual(['done']))
    expect(vi.mocked(server.link).mock.lastCall![3].leaveOut).toEqual(['a1'])
    expect(runner.getSnapshot().run!.parts[0]!.leaveOut).toEqual(['a1'])
  })

  it('says when nothing of a part is left', async () => {
    const server = api({ link: vi.fn(async () => Promise.reject(new ApiError({ status: 404, code: 'not_found' }))) })
    const runner = start(1, { api: server })
    await idle(runner)
    expect(statuses(runner)).toEqual(['empty'])
  })

  it('stops when asked, and remembers across a reload what is done', async () => {
    const toFolder = vi.fn((_f: unknown, l: PartLink, _a: unknown, o: { signal: AbortSignal }) => {
      if (toFolder.mock.calls.length === 1) return Promise.resolve(l.fileName)
      return new Promise<string>((_, reject) => o.signal.addEventListener('abort', () => reject(o.signal.reason as Error)))
    })
    const runner = start(3, { api: api(), toFolder: toFolder as never })
    await vi.waitFor(() => expect(toFolder).toHaveBeenCalledTimes(2))
    // As a page that was closed at this moment left it.
    const closed = new ExportRunner('u1', { api: api() })
    expect(statuses(closed)).toEqual(['done', 'todo', 'todo'])
    expect(closed.getSnapshot().run!.parts[1]).toMatchObject({ reason: 'interrupted' })
    expect(closed.needsFolder).toBe(true)
    runner.stop()
    await idle(runner)
    expect(statuses(runner)).toEqual(['done', 'todo', 'todo'])
    expect(new ExportRunner('u2', { api: api() }).getSnapshot().run).toBeNull()
    runner.discard()
    expect(new ExportRunner('u1', { api: api() }).getSnapshot().run).toBeNull()
  })
})
