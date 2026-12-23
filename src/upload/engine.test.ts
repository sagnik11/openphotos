import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { SpeedMeter, UploadEngine, bytesOfParts, classify, type EngineDeps, type UploadSnapshot } from './engine'
import { FakeHasher, FakeTransport, makeFile } from './fakes'
import { MemoryQueueStore } from './queueStore'
import { TransportError } from './transport'

const tick = (ms = 0) => vi.advanceTimersByTimeAsync(ms)
/** Lets promise chains run to the next timer or idle point. */
const settle = async () => {
  for (let i = 0; i < 200; i++) await tick(0)
}

function setup(options: EngineDeps['options'] = {}, over: Partial<EngineDeps> = {}) {
  const transport = new FakeTransport()
  const hasher = new FakeHasher()
  const store = new MemoryQueueStore()
  let n = 0
  const engine = new UploadEngine({
    transport,
    hasher,
    store,
    options: { checkBatchMs: 0, ...options },
    random: () => 1,
    makeId: () => `id-${++n}`,
    online: true,
    ...over,
  })
  const state = (i = 0): UploadSnapshot['items'][number] => engine.getSnapshot().items[i]
  return { engine, transport, hasher, store, state }
}

/** Releases held parts until nothing more is held or running. */
async function drain(transport: FakeTransport) {
  for (let i = 0; i < 200; i++) {
    await settle()
    if (transport.held.length === 0) return
    for (const h of [...transport.held]) h.release()
  }
}

beforeEach(() => {
  vi.useFakeTimers()
})
afterEach(() => {
  vi.useRealTimers()
})

describe('concurrency', () => {
  it('runs at most maxFiles files, partsPerFile parts per file and maxParts parts overall', async () => {
    const { engine, transport, state } = setup({ maxFiles: 2, partsPerFile: 2, maxParts: 3 })
    transport.hold = true
    engine.add(Array.from({ length: 5 }, (_, i) => makeFile(`f${i}.jpg`, 40)))
    await settle()

    // 2 files started, 3 permits shared: 3 parts in flight, no file above 2.
    expect(transport.held).toHaveLength(3)
    const perFile = new Map<string, number>()
    for (const h of transport.held) perFile.set(h.id, (perFile.get(h.id) ?? 0) + 1)
    expect(Math.max(...perFile.values())).toBeLessThanOrEqual(2)
    expect(perFile.size).toBeLessThanOrEqual(2)
    expect(engine.getSnapshot().summary.queued).toBe(3)

    await drain(transport)
    expect(transport.maxInFlight).toBeLessThanOrEqual(3)
    expect(engine.getSnapshot().items.every((i) => i.state === 'done')).toBe(true)
    expect(state(4).percent).toBe(100)
  })

  it('defaults to 3 files and 2 parts each', () => {
    const { engine } = setup()
    expect(engine.options.maxFiles).toBe(3)
    expect(engine.options.partsPerFile).toBe(2)
    expect(engine.options.maxParts).toBe(6)
  })
})

describe('retries', () => {
  it('retries a failed part with exponential backoff', async () => {
    const { engine, transport, state } = setup()
    transport.partBehavior = (_id, part, attempt) => (part === 1 && attempt <= 2 ? new TransportError('network') : undefined)
    engine.add([makeFile('a.jpg', 10)])
    await settle()
    expect(transport.putLog.filter((p) => p.part === 1)).toHaveLength(1)
    expect(state().waiting).toBe('retry')

    await tick(999)
    expect(transport.putLog).toHaveLength(1)
    await tick(1) // 1 s: second attempt, which fails too
    await settle()
    expect(transport.putLog).toHaveLength(2)
    await tick(1999)
    expect(transport.putLog).toHaveLength(2)
    await tick(1) // 2 s later: the third attempt succeeds
    await settle()
    expect(transport.putLog).toHaveLength(3)
    expect(state().state).toBe('done')
  })

  it('honours Retry-After on 429', async () => {
    const { engine, transport, state } = setup()
    transport.partBehavior = (_id, _part, attempt) =>
      attempt === 1 ? new TransportError('http', { status: 429, code: 'rate_limited', retryAfterMs: 7000 }) : undefined
    engine.add([makeFile('a.jpg', 10)])
    await settle()
    await tick(6900)
    expect(transport.putLog).toHaveLength(1)
    await tick(100)
    await settle()
    expect(transport.putLog).toHaveLength(2)
    expect(state().state).toBe('done')
  })

  it('fails the file after the retry budget and keeps the session for Retry', async () => {
    const { engine, transport, state, store } = setup({ retry: { lastingMs: 2000 } })
    transport.partBehavior = () => new TransportError('http', { status: 503, code: 'storage_unavailable' })
    engine.add([makeFile('a.jpg', 10)])
    await settle()
    await tick(60_000)
    await settle()
    expect(state().state).toBe('failed')
    expect(state().error?.retryable).toBe(true)
    expect(store.records.size).toBe(1)

    transport.partBehavior = () => undefined
    engine.retry('id-1')
    await settle()
    expect(state().state).toBe('done')
    expect(store.records.size).toBe(0)
  })

  it('does not retry a 413 and reports the limit', async () => {
    const { engine, transport, state } = setup()
    transport.partBehavior = () =>
      new TransportError('http', { status: 413, code: 'file_too_large', message: 'too big', detail: { maxBytes: 1234 } })
    engine.add([makeFile('a.jpg', 10)])
    await settle()
    expect(transport.putLog).toHaveLength(1)
    expect(state().state).toBe('failed')
    expect(state().error).toMatchObject({ code: 'too-large', maxBytes: 1234, retryable: false })
  })
})

describe('409 and other session loss', () => {
  it('starts a new session, with a new hash, after part_mismatch', async () => {
    const { engine, transport, hasher, state } = setup()
    transport.partBehavior = (id, part) =>
      id === 's1' && part === 2 ? new TransportError('http', { status: 409, code: 'part_mismatch' }) : undefined
    engine.add([makeFile('a.jpg', 30)])
    await settle()
    expect(transport.created).toHaveLength(2)
    expect(hasher.calls.filter((c) => c.wantSha)).toHaveLength(2)
    expect(state().state).toBe('done')
    expect(transport.completed).toEqual(['s2'])
  })

  it('starts a new session after 410 and gives up after maxRestarts', async () => {
    const { engine, transport, state } = setup({ maxRestarts: 2 })
    transport.partBehavior = () => new TransportError('http', { status: 410, code: 'upload_expired' })
    engine.add([makeFile('a.jpg', 10)])
    await settle()
    expect(transport.created).toHaveLength(3)
    expect(state().state).toBe('failed')
    expect(state().error?.code).toBe('expired')
  })

  it('sends parts the server lists as missing at complete, then completes again', async () => {
    const { engine, transport, state } = setup()
    transport.completeBehavior = (id, call) => {
      if (call === 1) {
        transport.sessions.get(id)!.received.delete(2)
        return new TransportError('http', { status: 409, code: 'parts_missing', detail: { missingParts: [2] } })
      }
      return { state: 'complete', assetId: 'a', duplicate: false }
    }
    engine.add([makeFile('a.jpg', 20)])
    await settle()
    expect(transport.putLog.map((p) => p.part)).toEqual([1, 2, 2])
    expect(state().state).toBe('done')
  })

  it('polls while the server verifies a large file', async () => {
    const { engine, transport, state } = setup({ pollMs: 1000 })
    transport.completeBehavior = () => ({ state: 'verifying' })
    engine.add([makeFile('a.jpg', 10)])
    await settle()
    expect(state().state).toBe('finishing')
    transport.sessions.get('s1')!.state = 'complete'
    await tick(1000)
    await settle()
    expect(state().state).toBe('done')
  })
})

describe('pause, resume, cancel', () => {
  it('pause aborts the requests in flight; resume asks the server and sends only what is missing', async () => {
    const { engine, transport, state } = setup({ partsPerFile: 1 })
    transport.hold = true
    engine.add([makeFile('a.jpg', 40)])
    await settle()
    transport.held[0].release() // part 1 stored
    await settle()
    const inFlight = transport.held[0]
    expect(inFlight.part).toBe(2)

    engine.pause('id-1')
    expect(state().state).toBe('paused')
    expect(inFlight.signal.aborted).toBe(true)
    await settle()
    expect(transport.held).toHaveLength(0)

    transport.hold = false
    engine.resume('id-1')
    await settle()
    expect(transport.statusCalls).toEqual(['s1'])
    expect(transport.putLog.map((p) => p.part)).toEqual([1, 2, 2, 3, 4])
    expect(state().state).toBe('done')
  })

  it('cancel stops at once and deletes the session', async () => {
    const { engine, transport, store } = setup()
    transport.hold = true
    engine.add([makeFile('a.jpg', 40)])
    await settle()
    const signals = transport.held.map((h) => h.signal)
    engine.cancel('id-1')
    expect(signals.every((s) => s.aborted)).toBe(true)
    expect(engine.getSnapshot().items).toHaveLength(0)
    expect(transport.aborted).toEqual(['s1'])
    await settle()
    expect(store.records.size).toBe(0)
  })

  it('pauseAll and resumeAll act on every file', async () => {
    const { engine, transport } = setup({ maxFiles: 1 })
    transport.hold = true
    engine.add([makeFile('a.jpg', 20), makeFile('b.jpg', 20)])
    await settle()
    engine.pauseAll()
    expect(engine.getSnapshot().summary.paused).toBe(2)
    expect(engine.getSnapshot().summary.busy).toBe(false)
    transport.hold = false
    engine.resumeAll()
    await settle()
    expect(engine.getSnapshot().summary.done).toBe(2)
  })
})

describe('progress', () => {
  it('computes bytes, percent, speed and eta from part progress events', async () => {
    const { engine, transport, state } = setup({ partsPerFile: 1 })
    transport.partSize = 1000
    transport.hold = true
    engine.add([makeFile('a.jpg', 4000)])
    await settle()
    const part = transport.held[0]
    part.progress(250)
    await tick(1000)
    part.progress(750)
    expect(state().bytesDone).toBe(750)
    expect(state().percent).toBe(18) // floor(750 / 4000)
    expect(state().speed).toBeCloseTo(500, -1) // 500 bytes in the last second
    expect(state().etaSeconds).toBe(7) // 3250 left at 500 B/s, rounded up
    const { summary } = engine.getSnapshot()
    expect(summary.bytesTotal).toBe(4000)
    expect(summary.percent).toBe(18)

    part.release()
    await settle()
    expect(state().bytesDone).toBe(1000)
    await drain(transport)
    expect(engine.getSnapshot().summary.percent).toBe(100)
  })

  it('throttles notifications for progress-only changes', async () => {
    const { engine, transport } = setup({ partsPerFile: 1, progressThrottleMs: 200 })
    transport.hold = true
    engine.add([makeFile('a.jpg', 40)])
    await settle()
    const listener = vi.fn()
    engine.subscribe(listener)
    for (let i = 1; i <= 9; i++) transport.held[0].progress(i)
    expect(listener.mock.calls.length).toBeLessThanOrEqual(1)
    await tick(250)
    expect(listener.mock.calls.length).toBeLessThanOrEqual(2)
    // The snapshot is always current, whatever was notified.
    expect(engine.getSnapshot().items[0].bytesDone).toBe(9)
  })

  it('SpeedMeter reports zero once data stops', () => {
    const m = new SpeedMeter()
    m.record(0, 0)
    m.record(1000, 2000)
    expect(m.rate(1000)).toBe(2000)
    expect(m.rate(10_000)).toBe(0)
  })

  it('bytesOfParts counts a short last part', () => {
    expect(bytesOfParts(25, 10, [1, 3])).toBe(15)
    expect(bytesOfParts(25, 10, [1, 2, 3, 4])).toBe(25)
  })
})

describe('resume after a reload', () => {
  async function interrupted() {
    const ctx = setup()
    ctx.transport.hold = true
    ctx.transport.partSize = 10
    ctx.engine.add([makeFile('a.jpg', 40)])
    await settle()
    expect(ctx.store.records.size).toBe(1) // the session is saved as soon as it exists
    return ctx
  }

  it('shows an interrupted upload and resumes it from the server status, sending only the missing parts', async () => {
    const first = await interrupted()
    // "Reload": a new engine and transport, the same store; the server kept parts 1 and 2.
    const transport = new FakeTransport()
    transport.seed('s1', 40, [1, 2])
    transport.open = [transport.info('s1')]
    const hasher = new FakeHasher()
    const engine = new UploadEngine({
      transport,
      hasher,
      store: first.store,
      options: { checkBatchMs: 0 },
      online: true,
    })
    await engine.restore()
    expect(engine.getSnapshot().summary.interrupted).toBe(1)
    expect(engine.getSnapshot().items[0]).toMatchObject({ name: 'a.jpg', state: 'interrupted', file: null })

    // Re-select: same name, size and modified time.
    expect(engine.add([makeFile('a.jpg', 40)])).toMatchObject({ added: 0, resumed: 1 })
    await settle()
    expect(transport.created).toHaveLength(0)
    expect(transport.statusCalls).toEqual(['s1'])
    expect(transport.putLog.map((p) => p.part)).toEqual([3, 4])
    expect(engine.getSnapshot().items[0].state).toBe('done')
    expect(first.store.records.size).toBe(0)
  })

  it('resumes a file picked again with another date, as iPhones hand it out, once its content agrees', async () => {
    const first = await interrupted()
    const transport = new FakeTransport()
    transport.seed('s1', 40, [1, 2])
    transport.open = [transport.info('s1')]
    const engine = new UploadEngine({ transport, hasher: new FakeHasher(), store: first.store, options: { checkBatchMs: 0 }, online: true })
    await engine.restore()

    const again = new File([makeFile('a.jpg', 40)], 'a.jpg', { type: 'image/jpeg', lastModified: 1_900_000_000_000 })
    expect(engine.add([again])).toMatchObject({ added: 0, resumed: 1 })
    await settle()
    expect(transport.created).toHaveLength(0)
    expect(transport.putLog.map((p) => p.part)).toEqual([3, 4])
    expect(engine.getSnapshot().items[0].state).toBe('done')
  })

  it('does not resume a different file with the same name, size and date', async () => {
    const first = await interrupted()
    const transport = new FakeTransport()
    transport.seed('s1', 40, [1, 2])
    transport.open = [transport.info('s1')]
    const hasher = new FakeHasher()
    hasher.hash = async (_file: File, { wantSha }: { wantSha: boolean }) => ({
      sha256: wantSha ? 'sha-other' : null,
      fingerprint: 'a-different-fingerprint',
    })
    const engine = new UploadEngine({ transport, hasher, store: first.store, options: { checkBatchMs: 0 }, online: true })
    await engine.restore()
    engine.add([makeFile('a.jpg', 40)])
    await settle()
    expect(transport.aborted).toEqual(['s1'])
    expect(transport.created).toHaveLength(1)
    expect(transport.putLog.map((p) => p.part)).toEqual([1, 2, 3, 4])
  })

  it('drops saved uploads the server no longer has open, and expired ones', async () => {
    const first = await interrupted()
    const record = [...first.store.records.values()][0]
    first.store.records.set('old', { ...record, id: 'old', sessionId: 's9', expiresAt: 1 })
    const transport = new FakeTransport()
    transport.open = [] // nothing is open any more
    const engine = new UploadEngine({
      transport,
      hasher: new FakeHasher(),
      store: first.store,
      online: true,
      now: () => 10_000,
    })
    await engine.restore()
    expect(engine.getSnapshot().items).toHaveLength(0)
    await settle()
    expect(first.store.records.size).toBe(0)
  })

  it('discarding an interrupted upload deletes its session', async () => {
    const first = await interrupted()
    const transport = new FakeTransport()
    transport.seed('s1', 40, [1])
    transport.open = [transport.info('s1')]
    const engine = new UploadEngine({ transport, hasher: new FakeHasher(), store: first.store, online: true })
    await engine.restore()
    engine.cancel('id-1')
    expect(transport.aborted).toEqual(['s1'])
    expect(engine.getSnapshot().items).toHaveLength(0)
  })
})

describe('duplicates', () => {
  it('skips the upload when the bulk check knows the hash', async () => {
    const { engine, transport, state } = setup({ checkBatchMs: 20 })
    transport.known = { 'sha-a.jpg': 'asset-9' }
    engine.add([makeFile('a.jpg', 40), makeFile('b.jpg', 40)])
    await tick(30)
    await settle()
    expect(transport.checkCalls).toEqual([['sha-a.jpg', 'sha-b.jpg']]) // one request for both
    expect(state(0)).toMatchObject({ state: 'duplicate', assetId: 'asset-9', percent: 100 })
    expect(transport.created.map((c) => c.fileName)).toEqual(['b.jpg'])
    expect(transport.putLog.every((p) => p.id === 's1')).toBe(true)
  })

  it('treats a duplicate answer at create as done without sending parts', async () => {
    const { engine, transport, state } = setup()
    transport.duplicateShas.add('sha-a.jpg')
    engine.add([makeFile('a.jpg', 40)])
    await settle()
    expect(state().state).toBe('duplicate')
    expect(transport.putLog).toHaveLength(0)
    expect(engine.getSnapshot().summary.duplicate).toBe(1)
  })

  it('still creates a session when the check request fails', async () => {
    const { engine, transport, state } = setup()
    transport.check = async () => {
      throw new TransportError('network')
    }
    engine.add([makeFile('a.jpg', 10)])
    await settle()
    expect(state().state).toBe('done')
  })
})

describe('offline', () => {
  it('waits for the network without using up retries, then continues by itself', async () => {
    const { engine, transport, state } = setup({ retry: { attempts: 2 } })
    let failing = true
    transport.partBehavior = () => (failing ? new TransportError('network') : undefined)
    engine.add([makeFile('a.jpg', 10)])
    await settle()
    engine.setOnline(false)
    await tick(120_000) // far longer than the retry budget
    await settle()
    expect(state().state).toBe('uploading')
    expect(state().waiting).toBe('network')
    expect(engine.getSnapshot().summary.offline).toBe(true)

    failing = false
    engine.setOnline(true)
    await settle()
    expect(state().state).toBe('done')
  })
})

describe('no bucket', () => {
  const noBucket = () => new TransportError('http', { status: 503, code: 'storage_not_configured', retryAfterMs: 30_000 })

  it('sends nothing while there is no bucket, and everything once there is one', async () => {
    const { engine, transport, state } = setup()
    engine.setStorage('not_connected')
    engine.add([makeFile('a.jpg', 40), makeFile('b.jpg', 40)])
    await settle()
    await tick(10 * 60_000)
    expect(transport.putLog).toHaveLength(0)
    expect(state()).toMatchObject({ state: 'queued', waiting: 'storage' })
    expect(engine.getSnapshot().summary).toMatchObject({ storage: 'not_connected', busy: true, failed: 0 })

    engine.setStorage(null)
    await settle()
    expect(engine.getSnapshot().items.every((i) => i.state === 'done')).toBe(true)
    expect(engine.getSnapshot().summary.storage).toBeNull()
  })

  it('stops the whole queue when an upload is refused for it, without using up retries', async () => {
    const { engine, transport, state } = setup({ maxFiles: 1, retry: { attempts: 1 } })
    let missing = true
    transport.partBehavior = () => (missing ? noBucket() : undefined)
    engine.add([makeFile('a.jpg', 10), makeFile('b.jpg', 10)])
    await settle()
    await tick(10 * 60_000)
    expect(transport.putLog).toHaveLength(1)
    expect(state(0)).toMatchObject({ state: 'uploading', waiting: 'storage', error: null })
    expect(state(1)).toMatchObject({ state: 'queued', waiting: 'storage' })

    missing = false
    engine.setStorage(null)
    await settle()
    expect(state(0).state).toBe('done')
    expect(state(1).state).toBe('done')
  })

  it('waits for the network and the bucket, whichever comes back first', async () => {
    const { engine, transport, state } = setup()
    transport.partBehavior = () => (engine.getSnapshot().summary.storage === null && transport.putLog.length === 1 ? noBucket() : undefined)
    engine.add([makeFile('a.jpg', 10)])
    await settle()
    engine.setOnline(false)
    engine.setStorage(null)
    await settle()
    expect(state()).toMatchObject({ state: 'uploading', waiting: 'network' })
    engine.setOnline(true)
    await settle()
    expect(state().state).toBe('done')
  })

  it('can be paused and cancelled while it waits', async () => {
    const { engine, transport, state } = setup()
    transport.partBehavior = () => noBucket()
    engine.add([makeFile('a.jpg', 10)])
    await settle()
    engine.pause('id-1')
    await settle()
    expect(state()).toMatchObject({ state: 'paused', waiting: null })
    engine.cancelAll()
    await settle()
    expect(engine.getSnapshot().items).toEqual([])
  })
})

describe('classify', () => {
  it('tells what is wrong behind a 503', () => {
    const http = (status: number, code?: string) => classify(new TransportError('http', { status, code }))
    expect(http(503, 'storage_not_configured')).toEqual({ action: 'wait-storage', problem: 'not_connected' })
    expect(http(503, 'credentials_unreadable')).toEqual({ action: 'wait-storage', problem: 'unreadable' })
    expect(http(503, 'storage_unavailable')).toMatchObject({ action: 'retry', error: { code: 'bucket' } })
    expect(http(503, 'previous_part_missing')).toMatchObject({ action: 'retry' })
    expect(http(409, 'bucket_refused')).toMatchObject({ action: 'fatal', error: { code: 'bucket-refused', retryable: true } })
    expect(http(503, 'key_missing')).toMatchObject({ action: 'fatal', error: { code: 'keys', retryable: true } })
    expect(http(503, 'keys_not_checked')).toMatchObject({ action: 'retry', error: { code: 'keys' } })
    expect(http(503)).toMatchObject({ action: 'retry', error: { code: 'starting' } })
    expect(http(502)).toMatchObject({ action: 'retry', error: { code: 'starting' } })
    expect(http(500)).toMatchObject({ action: 'retry', error: { code: 'server' } })
  })

  it('maps statuses to actions', () => {
    const http = (status: number, code?: string, detail?: Record<string, unknown>) =>
      classify(new TransportError('http', { status, code, detail }))
    expect(classify(new TransportError('network')).action).toBe('retry')
    expect(http(503, 'storage_unavailable').action).toBe('retry')
    expect(http(429).action).toBe('retry')
    expect(http(409, 'part_mismatch').action).toBe('restart')
    expect(http(410).action).toBe('restart')
    expect(http(415).action).toBe('fatal')
    expect(http(401).action).toBe('wait-signin')
    expect(http(403).action).toBe('fatal')
    expect(http(409, 'parts_missing', { missingParts: [3] })).toEqual({ action: 'missing', parts: [3] })
  })
})

describe('uploading into an album', () => {
  it('reports each finished file with its album, the existing asset for a duplicate', async () => {
    const { engine, transport } = setup({ checkBatchMs: 20 })
    transport.known = { 'sha-a.jpg': 'asset-9' }
    const finished: unknown[] = []
    engine.onFinished((f) => finished.push(f))
    engine.add([makeFile('a.jpg', 40), makeFile('b.jpg', 40)], { albumId: 'al1' })
    engine.add([makeFile('c.jpg', 40)])
    await tick(30)
    await drain(transport)
    expect(finished).toEqual(
      expect.arrayContaining([
        { id: 'id-1', assetId: 'asset-9', albumId: 'al1', state: 'duplicate' },
        expect.objectContaining({ id: 'id-2', albumId: 'al1', state: 'done' }),
        expect.objectContaining({ id: 'id-3', albumId: null, state: 'done' }),
      ]),
    )
    expect(engine.getSnapshot().items.map((i) => i.albumId)).toEqual(['al1', 'al1', null])
  })

  it('keeps the album with the saved queue record, so an upload resumed after a reload still goes there', async () => {
    const first = setup()
    first.transport.hold = true
    first.transport.partSize = 10
    first.engine.add([makeFile('a.jpg', 40)], { albumId: 'al1' })
    await settle()
    expect([...first.store.records.values()][0]).toMatchObject({ albumId: 'al1' })

    const transport = new FakeTransport()
    transport.seed('s1', 40, [1, 2])
    transport.open = [transport.info('s1')]
    const engine = new UploadEngine({ transport, hasher: new FakeHasher(), store: first.store, options: { checkBatchMs: 0 }, online: true })
    const finished: Array<{ albumId: string | null }> = []
    engine.onFinished((f) => finished.push(f))
    await engine.restore()
    expect(engine.getSnapshot().items[0]).toMatchObject({ state: 'interrupted', albumId: 'al1' })
    // Re-selected from the top bar (no album given): it still goes to the album it was meant for.
    engine.add([makeFile('a.jpg', 40)])
    await settle()
    expect(engine.getSnapshot().items[0].state).toBe('done')
    expect(finished).toEqual([expect.objectContaining({ albumId: 'al1' })])
  })
})
