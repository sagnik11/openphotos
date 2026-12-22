import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { UploadEngine, type EngineDeps } from './engine'
import { FakeHasher, HugeFile, WholeTransport, makeFile } from './fakes'
import { MemoryQueueStore } from './queueStore'
import { NEEDS_SESSION, TransportError } from './transport'

const settle = async () => {
  for (let i = 0; i < 100; i++) await vi.advanceTimersByTimeAsync(1)
}

function setup(options: EngineDeps['options'] = {}) {
  const transport = new WholeTransport()
  const hasher = new FakeHasher()
  let n = 0
  const engine = new UploadEngine({
    transport,
    hasher,
    store: new MemoryQueueStore(),
    options: { ahead: 24, checkBatchMs: 5, ...options },
    random: () => 1,
    makeId: () => `id-${++n}`,
    online: true,
  })
  const states = () => Object.fromEntries(engine.getSnapshot().items.map((i) => [i.name, i.state]))
  return { engine, transport, hasher, states }
}

const photos = (count: number) => Array.from({ length: count }, (_, i) => makeFile(`${i + 1}.jpg`, 40))

beforeEach(() => {
  vi.useFakeTimers()
})
afterEach(() => {
  vi.useRealTimers()
})

describe('a small file', () => {
  it('takes one request, without a session', async () => {
    const { engine, transport, states } = setup()
    engine.add(photos(1))
    await settle()
    expect(states()).toEqual({ '1.jpg': 'done' })
    expect(engine.getSnapshot().items[0]).toMatchObject({ assetId: 'asset-1.jpg', percent: 100 })
    expect(transport.whole).toEqual(['1.jpg'])
    expect([transport.created, transport.putLog, transport.completed]).toEqual([[], [], []])
  })

  it('goes through a session if the server asks for one, and so do the files after it', async () => {
    const { engine, transport, states } = setup({ maxFiles: 1 })
    transport.wholeBehavior = () => new TransportError('http', { status: 405, code: NEEDS_SESSION })
    engine.add(photos(3))
    await settle()
    expect(Object.values(states())).toEqual(['done', 'done', 'done'])
    expect(transport.whole).toEqual(['1.jpg'])
    expect(transport.created).toHaveLength(3)
  })

  it('is sent again when the answer was lost, and is then no copy of itself', async () => {
    const { engine, transport, states } = setup()
    transport.wholeBehavior = (_name, attempt) =>
      attempt === 1 ? new TransportError('network') : { assetId: 'asset-1', duplicate: true }
    engine.add(photos(1))
    await settle()
    await vi.advanceTimersByTimeAsync(2000)
    await settle()
    expect(transport.whole).toHaveLength(2)
    expect(states()).toEqual({ '1.jpg': 'done' })
  })

  it('goes through a session when nothing ever answers, as behind a proxy that stops large requests', async () => {
    const { engine, transport, states } = setup()
    transport.wholeBehavior = () => new TransportError('network')
    engine.add(photos(1))
    for (let i = 0; i < 5; i++) {
      await vi.advanceTimersByTimeAsync(2000)
      await settle()
    }
    expect(states()).toEqual({ '1.jpg': 'done' })
    expect(transport.whole).toHaveLength(2)
    expect(transport.created).toHaveLength(1)
  })

  it('waits when the bucket did not take the copy of the key, as for any other trouble with the bucket', async () => {
    const { engine, transport, states } = setup()
    transport.wholeBehavior = (name, attempt) =>
      attempt === 1
        ? new TransportError('http', { status: 503, code: 'key_copy_unavailable', retryAfterMs: 5000 })
        : { assetId: `asset-${name}`, duplicate: false }
    engine.add(photos(3))
    await settle()
    expect(new Set(Object.values(states()))).toEqual(new Set(['uploading']))
    await vi.advanceTimersByTimeAsync(5000)
    await settle()
    expect(new Set(Object.values(states()))).toEqual(new Set(['done']))
  })

  it('uses a session when it is larger than a part', async () => {
    const { engine, transport, states } = setup()
    transport.partSize = 8 * 1024 * 1024
    engine.add([new HugeFile('raw.dng', 30 * 1024 * 1024)])
    await settle()
    expect(states()).toEqual({ 'raw.dng': 'done' })
    expect(transport.whole).toEqual([])
    expect(transport.putLog).toHaveLength(4)
  })
})

describe('files that wait', () => {
  it('are looked for in the library together before their turn, and not again then', async () => {
    const { engine, transport, hasher, states } = setup({ maxFiles: 2 })
    const list = photos(10)
    const { sha256 } = await hasher.hash(list[4], { wantSha: true })
    transport.known = { [sha256!]: 'asset-5' }
    transport.holdWhole = true
    engine.add(list)
    await settle()
    expect(transport.whole).toEqual(['1.jpg', '2.jpg'])
    expect(states()).toMatchObject({ '3.jpg': 'queued', '5.jpg': 'duplicate', '10.jpg': 'queued' })
    expect(transport.checkCalls.flat()).toHaveLength(10)
    const asked = transport.checkCalls.length
    expect(asked).toBeLessThanOrEqual(2)

    transport.holdWhole = false
    for (const held of transport.heldWhole) held.release()
    await settle()
    expect(Object.values(states()).filter((s) => s === 'done')).toHaveLength(9)
    expect(transport.whole).not.toContain('5.jpg')
    expect(transport.checkCalls).toHaveLength(asked)
  })

  it('are read ahead only so far', async () => {
    const { engine, transport, hasher } = setup({ maxFiles: 1, ahead: 3 })
    transport.holdWhole = true
    engine.add(photos(10))
    await settle()
    expect(hasher.calls.map((c) => c.name)).toEqual(['1.jpg', '2.jpg', '3.jpg', '4.jpg'])
  })

  it('are sent all the same when the library could not be asked', async () => {
    const { engine, transport, states } = setup({ maxFiles: 1 })
    vi.spyOn(transport, 'check').mockRejectedValue(new TransportError('network'))
    engine.add(photos(3))
    await settle()
    expect(Object.values(states())).toEqual(['done', 'done', 'done'])
  })

  it('say so at their turn when they cannot be read', async () => {
    const { engine, hasher, states } = setup({ maxFiles: 1 })
    const hash = hasher.hash.bind(hasher)
    hasher.hash = (file, options) =>
      file.name === '2.jpg' ? Promise.reject(new DOMException('gone', 'NotReadableError')) : hash(file, options)
    engine.add(photos(3))
    await settle()
    expect(states()).toEqual({ '1.jpg': 'done', '2.jpg': 'failed', '3.jpg': 'done' })
    expect(engine.getSnapshot().items[1].error).toMatchObject({ code: 'unreadable' })
  })

  it('can be cancelled while they are being read', async () => {
    const { engine, transport } = setup({ maxFiles: 1 })
    transport.holdWhole = true
    engine.add(photos(3))
    engine.cancel('id-3')
    await settle()
    transport.holdWhole = false
    for (const held of transport.heldWhole) held.release()
    await settle()
    expect(transport.whole).toEqual(['1.jpg', '2.jpg'])
    expect(engine.getSnapshot().items.map((i) => i.name)).toEqual(['1.jpg', '2.jpg'])
  })
})
