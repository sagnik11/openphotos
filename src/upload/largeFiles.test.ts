import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { UploadEngine, type EngineDeps } from './engine'
import { FakeHasher, FakeTransport, HugeFile, makeFile } from './fakes'
import type { HashOptions } from './hasher'
import { MemoryQueueStore } from './queueStore'
import { TransportError } from './transport'

const GB = 1024 ** 3
const MB = 1024 ** 2

const settle = async () => {
  for (let i = 0; i < 200; i++) await vi.advanceTimersByTimeAsync(0)
}

/** Reads the ends of the file at once; the hash of a whole large file comes only when the test says so. */
class SlowHasher extends FakeHasher {
  background: Array<{ name: string; signal: AbortSignal; finish: () => void }> = []
  wholeInFront: string[] = []

  override async hash(file: File, options: HashOptions) {
    this.calls.push({ name: file.name, wantSha: options.wantSha })
    if (!options.background) {
      if (options.wantSha && file.size > 64 * MB) this.wholeInFront.push(file.name)
      // The two ends, as `fingerprintOf` reads them (its digest would take real time, not the test's).
      await file.slice(0, 64 * 1024).arrayBuffer()
      await file.slice(Math.max(0, file.size - 64 * 1024)).arrayBuffer()
      return { sha256: options.wantSha ? `sha-${file.name}` : null, fingerprint: `fp-${file.size}` }
    }
    return new Promise<{ sha256: string; fingerprint: string }>((resolve, reject) => {
      const finish = () => resolve({ sha256: `sha-${file.name}`, fingerprint: 'fp' })
      this.background.push({ name: file.name, signal: options.signal, finish })
      options.signal.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')))
    })
  }
}

function setup(options: EngineDeps['options'] = {}, store = new MemoryQueueStore()) {
  const transport = new FakeTransport()
  transport.partSize = 256 * MB
  const hasher = new SlowHasher()
  let n = 0
  const engine = new UploadEngine({
    transport,
    hasher,
    store,
    options: { checkBatchMs: 0, ...options },
    random: () => 1,
    makeId: () => `id-${++n}`,
    online: true,
  })
  const item = (name: string) => engine.getSnapshot().items.find((i) => i.name === name)!
  return { engine, transport, hasher, store, item }
}

beforeEach(() => {
  vi.useFakeTimers()
})
afterEach(() => {
  vi.useRealTimers()
})

describe('a very large file', () => {
  it('is sent at once, before anything but its two ends was read', async () => {
    const { engine, transport, hasher, item } = setup()
    transport.hold = true
    const video = new HugeFile('C0001.MOV', 10 * GB)
    engine.add([video])
    await settle()

    expect(item('C0001.MOV').state).toBe('uploading')
    expect(transport.held.map((h) => h.part)).toEqual([1, 2])
    expect(transport.created[0]).toMatchObject({ size: 10 * GB, sha256: undefined })
    expect(hasher.wholeInFront).toEqual([])
    expect(video.largestRead).toBeLessThanOrEqual(64 * 1024)
  })

  it('finishes without waiting for the background hash, and stops making it', async () => {
    const { engine, hasher, item } = setup()
    engine.add([new HugeFile('C0001.MOV', 5 * GB)])
    await settle()
    expect(item('C0001.MOV').state).toBe('done')
    expect(hasher.background[0].signal.aborted).toBe(true)
  })

  it('stops sending when the background hash shows that the library has it', async () => {
    const { engine, transport, hasher, store, item } = setup()
    transport.hold = true
    transport.known = { 'sha-C0001.MOV': 'asset-7' }
    engine.add([new HugeFile('C0001.MOV', 10 * GB)])
    await settle()
    const [first] = transport.held
    hasher.background[0].finish()
    await settle()

    expect(item('C0001.MOV')).toMatchObject({ state: 'duplicate', assetId: 'asset-7' })
    expect(first.signal.aborted).toBe(true)
    expect(transport.held).toHaveLength(0)
    expect(transport.aborted).toEqual(['s1'])
    expect(store.records.size).toBe(0)
  })

  it('finds a copy in the Trash, which the check does not name, by asking to create it', async () => {
    const { engine, transport, hasher, item } = setup()
    transport.hold = true
    transport.duplicateShas.add('sha-C0001.MOV')
    engine.add([new HugeFile('C0001.MOV', 10 * GB)])
    await settle()
    hasher.background[0].finish()
    await settle()
    expect(item('C0001.MOV')).toMatchObject({ state: 'duplicate', assetId: 'existing' })
    expect(transport.aborted).toEqual(['s1'])
  })

  it('goes on when the library does not have it, and removes the upload made to ask', async () => {
    const { engine, transport, hasher, item } = setup()
    transport.hold = true
    engine.add([new HugeFile('C0001.MOV', 10 * GB)])
    await settle()
    hasher.background[0].finish()
    await settle()
    expect(item('C0001.MOV').state).toBe('uploading')
    expect(transport.held.map((h) => [h.id, h.part])).toEqual([['s1', 1], ['s1', 2]])
    expect(transport.aborted).toEqual(['s2'])
  })

  it('hashes one large file at a time in the background', async () => {
    const { engine, transport, hasher } = setup()
    transport.hold = true
    engine.add([new HugeFile('a.mov', 5 * GB), new HugeFile('b.mov', 5 * GB)])
    await settle()
    expect(hasher.background.map((b) => b.name)).toEqual(['a.mov'])
    hasher.background[0].finish()
    await settle()
    expect(hasher.background.map((b) => b.name)).toEqual(['a.mov', 'b.mov'])
  })

  it('starts the background hash again after a pause', async () => {
    const { engine, transport, hasher, item } = setup()
    transport.hold = true
    engine.add([new HugeFile('a.mov', 5 * GB)])
    await settle()
    engine.pause('id-1')
    await settle()
    expect(hasher.background[0].signal.aborted).toBe(true)
    engine.resume('id-1')
    await settle()
    expect(item('a.mov').state).toBe('uploading')
    expect(hasher.background).toHaveLength(2)
  })
})

describe('photos next to large videos', () => {
  it('keeps a place for small files while videos are being sent', async () => {
    const { engine, transport, item } = setup()
    transport.hold = true
    engine.add([
      new HugeFile('a.mov', 5 * GB),
      new HugeFile('b.mov', 5 * GB),
      new HugeFile('c.mov', 5 * GB),
      makeFile('photo.jpg', 40),
    ])
    await settle()
    expect(item('a.mov').state).toBe('uploading')
    expect(item('b.mov').state).toBe('uploading')
    expect(item('c.mov').state).toBe('queued')
    expect(item('photo.jpg').state).toBe('uploading')

    for (const h of transport.held.filter((h) => h.id === 's3')) h.release()
    await settle()
    expect(item('photo.jpg').state).toBe('done')
    expect(item('c.mov').state).toBe('queued') // the free place is for the next photo
  })

  it('gives its place to the next file while the server checks a video', async () => {
    const { engine, transport, item } = setup({ maxFiles: 1 })
    transport.completeBehavior = () => ({ state: 'verifying' })
    engine.add([new HugeFile('a.mov', 5 * GB)])
    await settle()
    expect(item('a.mov').state).toBe('finishing')
    transport.hold = true
    engine.add([makeFile('photo.jpg', 40)])
    await settle()
    expect(item('photo.jpg').state).toBe('uploading')
  })
})

describe('a file the browser cannot read', () => {
  it('says so instead of failing without a reason', async () => {
    const { engine, item } = setup()
    const video = new HugeFile('C0001.MOV', 5 * GB)
    video.gone = true
    engine.add([video])
    await settle()
    expect(item('C0001.MOV')).toMatchObject({ state: 'failed', error: { code: 'unreadable' } })
  })

  it('is noticed in the middle, where it looks like a dropped connection', async () => {
    const { engine, transport, item } = setup()
    const video = new HugeFile('C0001.MOV', 5 * GB)
    transport.partBehavior = (_id, part) => {
      if (part !== 5) return undefined
      video.gone = true // the card was pulled out
      return new TransportError('network')
    }
    engine.add([video])
    await settle()
    expect(item('C0001.MOV')).toMatchObject({ state: 'failed', error: { code: 'unreadable', retryable: true } })
    expect(transport.putLog.filter((p) => p.part === 5)).toHaveLength(1)
  })

  it('says that it waits for the file when reading its first bytes takes long', async () => {
    const { engine, hasher, item } = setup()
    let answer = () => {}
    hasher.hash = () => new Promise((resolve) => (answer = () => resolve({ sha256: null, fingerprint: 'fp' })))
    engine.add([new HugeFile('cloud.mov', 5 * GB)])
    await settle()
    expect(item('cloud.mov').waiting).toBeNull()
    await vi.advanceTimersByTimeAsync(10_000)
    expect(item('cloud.mov').waiting).toBe('file')
    answer()
    await vi.advanceTimersByTimeAsync(0)
    expect(item('cloud.mov').waiting).toBeNull()
  })
})

describe('a reload before the server knows the file', () => {
  it('still lists the files that were waiting or being read, and takes them again', async () => {
    const first = setup({ maxFiles: 1 })
    first.transport.hold = true
    first.engine.add([new HugeFile('a.mov', 5 * GB), new HugeFile('b.mov', 5 * GB), makeFile('c.jpg', 40)], { albumId: 'al1' })
    // Not one request was answered yet.
    expect(first.store.records.size).toBe(3)

    const second = setup({}, first.store)
    await second.engine.restore()
    expect(second.engine.getSnapshot().items.map((i) => [i.name, i.state, i.albumId])).toEqual([
      ['a.mov', 'interrupted', 'al1'],
      ['b.mov', 'interrupted', 'al1'],
      ['c.jpg', 'interrupted', 'al1'],
    ])

    expect(second.engine.add([new HugeFile('b.mov', 5 * GB)])).toEqual({ added: 0, resumed: 1, ids: ['id-2'] })
    await settle()
    expect(second.item('b.mov').state).toBe('done')
    expect([...first.store.records.values()].map((r) => r.name)).toEqual(['a.mov', 'c.jpg'])
  })

  it('looks for a photo in the library again that was read but had no upload yet', async () => {
    const first = setup()
    first.transport.create = () => new Promise(() => {})
    first.engine.add([makeFile('c.jpg', 40)])
    await settle()

    const second = setup({}, first.store)
    second.transport.known = { 'sha-c.jpg': 'asset-7' }
    await second.engine.restore()
    second.engine.add([makeFile('c.jpg', 40)])
    await settle()
    expect(second.item('c.jpg')).toMatchObject({ state: 'duplicate', assetId: 'asset-7' })
    expect(second.transport.created).toHaveLength(0)
  })

  it('forgets them after a week', async () => {
    const first = setup()
    first.transport.hold = true
    first.engine.add([new HugeFile('a.mov', 5 * GB)])
    const [record] = first.store.records.values()
    first.store.records.set(record.id, { ...record, sessionId: null, createdAt: record.createdAt - 8 * 86_400_000 })
    const second = setup({}, first.store)
    await second.engine.restore()
    expect(second.engine.getSnapshot().items).toHaveLength(0)
  })
})

describe('a failure after every byte was sent', () => {
  // What the server answers when the bucket does not put the parts together.
  const refused = new TransportError('http', { status: 503, code: 'storage_unavailable', retryAfterMs: 5_000 })

  async function failAtTheEnd() {
    const t = setup({ retry: { lastingMs: 20_000 } })
    t.transport.completeBehavior = () => refused
    t.engine.add([new HugeFile('a.mov', 1600 * MB)])
    await settle()
    for (let i = 0; i < 10; i++) {
      await vi.advanceTimersByTimeAsync(5_000)
      await settle()
    }
    expect(t.item('a.mov')).toMatchObject({ state: 'failed', error: { code: 'bucket', retryable: true } })
    expect(t.transport.putLog).toHaveLength(7)
    t.transport.completeBehavior = () => ({ state: 'complete', assetId: 'asset-1', duplicate: false })
    return t
  }

  it('is retried by completing again, without sending the file again', async () => {
    const { engine, transport, item } = await failAtTheEnd()
    engine.retry('id-1')
    await settle()
    expect(item('a.mov')).toMatchObject({ state: 'done', assetId: 'asset-1' })
    expect(transport.putLog).toHaveLength(7)
    expect(transport.created).toHaveLength(1)
    expect(new Set(transport.completed)).toEqual(new Set(['s1']))
    expect(transport.aborted).toEqual([])
  })

  it('is picked up at the same place after a reload', async () => {
    const first = await failAtTheEnd()
    const second = setup({}, first.store)
    second.transport.seed('s1', 1600 * MB, [1, 2, 3, 4, 5, 6, 7])
    second.transport.open = [second.transport.info('s1')]
    await second.engine.restore()
    second.engine.add([new HugeFile('a.mov', 1600 * MB)])
    await settle()
    expect(second.item('a.mov').state).toBe('done')
    expect(second.transport.putLog).toEqual([])
    expect(second.transport.completed).toEqual(['s1'])
  })
})

describe('the same file is still being deleted', () => {
  it('keeps everything that was sent and tries only the last step again, for as long as it takes', async () => {
    const { engine, transport, item } = setup()
    const busy = new TransportError('http', { status: 503, code: 'asset_being_deleted', retryAfterMs: 15_000 })
    transport.completeBehavior = (_id, call) => (call <= 20 ? busy : { state: 'complete', assetId: 'asset-1', duplicate: false })
    engine.add([new HugeFile('a.mov', 5 * GB)])
    await settle()
    const sent = transport.putLog.length
    for (let i = 0; i < 20; i++) {
      await vi.advanceTimersByTimeAsync(15_000)
      await settle()
    }
    expect(item('a.mov').state).toBe('done')
    expect(transport.putLog).toHaveLength(sent)
    expect(transport.created).toHaveLength(1)
    expect(transport.aborted).toEqual([])
  })
})
