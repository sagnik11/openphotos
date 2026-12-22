import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { rangeFor, type Adaptive } from './connection'
import { UploadEngine } from './engine'
import { FakeHasher, FakeTransport, HugeFile, makeFile } from './fakes'
import { MemoryQueueStore } from './queueStore'
import { AbortedError, TransportError } from './transport'

const MB = 1024 ** 2
const STEP_MS = 100

/** A line to a server: `total` bytes a second for everybody, `each` for one request, and time for an answer. */
class Line extends FakeTransport {
  override partSize = 8 * MB
  total: number
  each: number
  answerMs = 200
  bytes = 0
  /** Requests on the line each second. */
  readonly history: number[] = []
  private readonly sending = new Set<{ left: number; size: number; progress: (loaded: number) => void; end: () => void }>()
  private steps = 0

  constructor(total: number, each: number) {
    super()
    this.total = total
    this.each = each
    setInterval(() => this.step(), STEP_MS)
  }

  private step() {
    if (this.steps++ % (1000 / STEP_MS) === 0) this.history.push(this.inFlight)
    const share = (Math.min(this.each, this.total / Math.max(1, this.sending.size)) * STEP_MS) / 1000
    for (const request of [...this.sending]) {
      const bytes = Math.min(share, request.left)
      request.left -= bytes
      this.bytes += bytes
      request.progress(request.size - request.left)
      if (request.left <= 0) {
        this.sending.delete(request)
        setTimeout(request.end, this.answerMs)
      }
    }
  }

  override async putPart(...[id, part, body, { signal, onProgress }]: Parameters<FakeTransport['putPart']>) {
    this.putLog.push({ id, part })
    this.inFlight++
    this.maxInFlight = Math.max(this.maxInFlight, this.inFlight)
    try {
      const failure = this.partBehavior(id, part, 1)
      if (failure) throw failure
      await new Promise<void>((resolve, reject) => {
        const request = { left: body.size, size: body.size, progress: onProgress, end: resolve }
        this.sending.add(request)
        signal.addEventListener('abort', () => {
          this.sending.delete(request)
          reject(new AbortedError())
        })
      })
      this.sessions.get(id)?.received.add(part)
      return { size: body.size }
    } finally {
      this.inFlight--
    }
  }

  /** The usual number of requests over the last seconds. */
  usual(seconds: number) {
    const last = this.history.slice(-seconds).sort((a, b) => a - b)
    return last[Math.floor(last.length / 2)]
  }
}

const RANGE = { min: 1, start: 4, max: 8 }

function setup(line: Line, adaptive: Partial<Adaptive> = {}) {
  let n = 0
  const engine = new UploadEngine({
    transport: line,
    hasher: new FakeHasher(),
    store: new MemoryQueueStore(),
    options: { checkBatchMs: 0, progressThrottleMs: 1000, adaptive: { range: () => RANGE, bytes: 64 * MB, ...adaptive } },
    random: () => 1,
    makeId: () => `id-${++n}`,
    online: true,
  })
  const item = (name: string) => engine.getSnapshot().items.find((i) => i.name === name)!
  return { engine, item }
}

/** Photos of 5 MB that take no memory. */
const photos = (count: number, from = 0) =>
  Array.from({ length: count }, (_, i) => new HugeFile(`p${from + i}.jpg`, 5 * MB))
const seconds = (n: number) => vi.advanceTimersByTimeAsync(n * 1000)

beforeEach(() => {
  vi.useFakeTimers()
})
afterEach(() => {
  vi.useRealTimers()
})

describe('uploads that follow the connection', () => {
  it('sends more at once while that makes the total faster, up to the ceiling', async () => {
    const line = new Line(100 * MB, 2 * MB) // each request is slow by itself, as over a long distance
    const { engine } = setup(line)
    engine.add(photos(400))
    await seconds(2)
    expect(line.maxInFlight).toBe(4)
    await seconds(90)
    expect(line.maxInFlight).toBe(8)
    expect(line.usual(30)).toBeGreaterThanOrEqual(6)
  })

  it('stays low on a line that a few requests fill', async () => {
    const line = new Line(MB, MB)
    const { engine } = setup(line)
    engine.add(photos(200))
    await seconds(300)
    expect(line.usual(120)).toBeLessThanOrEqual(3)
    expect(line.bytes / (300 * MB)).toBeGreaterThan(0.85) // and the line is not left idle for it
  })

  it('keeps what it learned for the next files', async () => {
    const line = new Line(100 * MB, 2 * MB)
    const { engine } = setup(line)
    engine.add(photos(200))
    await seconds(90)
    while (engine.getSnapshot().summary.busy) await seconds(5)
    line.maxInFlight = 0
    engine.add(photos(20, 1000))
    await seconds(2)
    expect(line.maxInFlight).toBeGreaterThanOrEqual(6)
  })

  it('sends less when the server says it is too much, and loses no file', async () => {
    const line = new Line(100 * MB, 2 * MB)
    const { engine } = setup(line)
    engine.add(photos(60))
    await seconds(20)
    line.partBehavior = () =>
      line.inFlight > 2 ? new TransportError('http', { status: 429, code: 'too_many_requests', retryAfterMs: 4000 }) : undefined
    await seconds(20)
    line.maxInFlight = 0
    await seconds(10)
    expect(line.maxInFlight).toBeLessThanOrEqual(3)
    while (engine.getSnapshot().summary.busy) await seconds(5)
    expect(engine.getSnapshot().summary).toMatchObject({ done: 60, failed: 0 })
  })

  it('does not take a server that is still starting for a line that is full', async () => {
    const line = new Line(100 * MB, 2 * MB)
    const { engine } = setup(line)
    let up = false
    line.partBehavior = () => (up ? undefined : new TransportError('http', { status: 503 }))
    const create = line.create.bind(line)
    line.create = (request) => (up ? create(request) : Promise.reject(new TransportError('http', { status: 503 })))
    engine.add(photos(40))
    await seconds(20)
    up = true
    await seconds(16)
    expect(line.maxInFlight).toBeGreaterThanOrEqual(4)
  })

  it('keeps to the bytes it may have in flight', async () => {
    const line = new Line(100 * MB, 2 * MB)
    const { engine } = setup(line, { bytes: 16 * MB })
    engine.add(photos(100))
    await seconds(60)
    expect(line.maxInFlight).toBe(3)
  })

  it('starts files in the order they were added', async () => {
    const line = new Line(100 * MB, 2 * MB)
    const { engine } = setup(line)
    const { ids } = engine.add(photos(50))
    while (engine.getSnapshot().summary.busy) await seconds(5)
    expect(ids).toEqual(engine.getSnapshot().items.map((i) => i.id))
    expect(line.created.map((r) => r.fileName)).toEqual(photos(50).map((f) => f.name))
  })

  it('obeys a lower ceiling at once, for example when the browser begins to save data', async () => {
    const line = new Line(100 * MB, 2 * MB)
    let max = 8
    const { engine } = setup(line, { range: () => ({ min: 1, start: Math.min(4, max), max }) })
    engine.add(photos(400))
    await seconds(60)
    max = 2
    await seconds(8)
    line.maxInFlight = 0
    await seconds(20)
    expect(line.maxInFlight).toBeLessThanOrEqual(2)
  })
})

describe('videos and photos together', () => {
  it('uses several parts for one video', async () => {
    const line = new Line(100 * MB, 2 * MB)
    const { engine } = setup(line)
    engine.add([new HugeFile('a.mov', 2000 * MB)])
    await seconds(30)
    expect(line.maxInFlight).toBe(4)
  })

  it('leaves room for photos, and photos leave room for a video', async () => {
    const line = new Line(20 * MB, 2 * MB)
    const { engine, item } = setup(line)
    engine.add(['a.mov', 'b.mov', 'c.mov', 'd.mov', 'e.mov'].map((name) => new HugeFile(name, 5000 * MB)))
    await seconds(10)
    expect(item('e.mov').state).toBe('queued')
    engine.add(photos(20))
    await seconds(60)
    expect(engine.getSnapshot().summary.done).toBe(20)
    expect(item('a.mov').bytesDone).toBeGreaterThan(50 * MB)
  })

  it('sends photos past a video even when only one part may be in flight', async () => {
    const line = new Line(2 * MB, 2 * MB)
    const { engine } = setup(line, { range: () => ({ min: 1, start: 1, max: 1 }) })
    engine.add([new HugeFile('a.mov', 5000 * MB)])
    await seconds(5)
    engine.add(photos(3))
    await seconds(30)
    expect(engine.getSnapshot().summary.done).toBe(3)
    expect(line.maxInFlight).toBe(1)
  })

  it('sends a part that came too early again only after the part before it', async () => {
    const line = new Line(100 * MB, 2 * MB)
    const { engine, item } = setup(line)
    const tries: number[] = []
    line.partBehavior = (id, part) => {
      if (part === 2) tries.push(line.sessions.get(id)!.received.has(1) ? 1 : 0)
      return part === 2 && !line.sessions.get(id)!.received.has(1)
        ? new TransportError('http', { status: 503, code: 'previous_part_missing', retryAfterMs: 100 })
        : undefined
    }
    engine.add([new HugeFile('a.mov', 100 * MB)])
    await seconds(120)
    expect(tries).toEqual([0, 1])
    expect(item('a.mov').state).toBe('done')
  })
})

describe('reading files to hash them', () => {
  it('keeps only so many bytes in memory at once', async () => {
    const line = new Line(100 * MB, 100 * MB)
    let reading = 0
    let most = 0
    const hasher = new FakeHasher()
    const engine = new UploadEngine({
      transport: line,
      store: new MemoryQueueStore(),
      options: { checkBatchMs: 0, adaptive: { range: () => RANGE, bytes: 64 * MB } },
      online: true,
      hasher: {
        async hash(file, options) {
          reading += file.size
          most = Math.max(most, reading)
          await new Promise((resolve) => setTimeout(resolve, 300))
          reading -= file.size
          return hasher.hash(file, options)
        },
      },
    })
    engine.add(Array.from({ length: 12 }, (_, i) => new HugeFile(`raw${i}.nef`, 40 * MB)))
    while (engine.getSnapshot().summary.busy) await seconds(5)
    expect(most).toBe(40 * MB)
    expect(engine.getSnapshot().summary.done).toBe(12)
  })
})

describe('add', () => {
  it('names the item of every file, in the order given, also for one that continues', async () => {
    const line = new Line(MB, MB)
    const { engine } = setup(line)
    const { ids } = engine.add([makeFile('a.jpg', 10), makeFile('b.jpg', 10)])
    expect(ids).toEqual(['id-1', 'id-2'])
  })
})

describe('rangeFor', () => {
  const usual = { protocol: 'h2', secure: true }

  it('starts at 4 and goes up to 8', () => {
    expect(rangeFor(usual)).toEqual({ min: 1, start: 4, max: 8 })
    expect(rangeFor({ ...usual, protocol: 'h3' }).max).toBe(8)
    expect(rangeFor({ ...usual, protocol: '' }).max).toBe(8) // a page from the cache does not say
  })

  it('leaves connections to the app where the browser has only six', () => {
    expect(rangeFor({ protocol: 'http/1.1', secure: true }).max).toBe(4)
    expect(rangeFor({ protocol: '', secure: false }).max).toBe(4)
  })

  it('respects Save-Data, and starts low on a line the browser calls slow', () => {
    expect(rangeFor({ ...usual, connection: { saveData: true } })).toEqual({ min: 1, start: 2, max: 2 })
    expect(rangeFor({ ...usual, connection: { effectiveType: '3g' } })).toEqual({ min: 1, start: 2, max: 8 })
  })
})
