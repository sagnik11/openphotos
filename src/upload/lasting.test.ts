import { act, renderHook } from '@testing-library/react'
import { createElement, type ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { AuthContext, type AuthState, type AuthValue } from '../auth/session'
import { UploadEngine, type EngineDeps } from './engine'
import { FakeHasher, FakeTransport, WholeTransport, makeFile } from './fakes'
import { letGo, uploadsWait } from './keep'
import { MemoryQueueStore } from './queueStore'
import { TransportError } from './transport'
import { useKeepTabOpen, useUploads } from './useUploads'

const HOUR = 3600_000

const settle = async () => {
  for (let i = 0; i < 60; i++) await vi.advanceTimersByTimeAsync(1)
}

function make<T extends FakeTransport>(transport: T, options: EngineDeps['options'] = {}, store = new MemoryQueueStore()) {
  let n = 0
  const engine = new UploadEngine({
    transport,
    hasher: new FakeHasher(),
    store,
    options: { checkBatchMs: 0, ...options },
    random: () => 1,
    makeId: () => `id-${++n}`,
    online: true,
  })
  const states = () => Object.fromEntries(engine.getSnapshot().items.map((i) => [i.name, i.state]))
  return { engine, transport, store, states, first: () => engine.getSnapshot().items[0] }
}

beforeEach(() => {
  vi.useFakeTimers()
})
afterEach(() => {
  letGo()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('trouble that lasts', () => {
  it.each([
    ['no network', new TransportError('network')],
    ['a server that is not there', new TransportError('http', { status: 502 })],
    ['a bucket that is not there', new TransportError('http', { status: 503, code: 'storage_unavailable' })],
  ])('%s is waited out for hours', async (_name, error) => {
    const { engine, transport, states } = make(new FakeTransport())
    transport.partBehavior = () => error
    engine.add([makeFile('a.mov', 40), makeFile('b.mov', 40)])
    await vi.advanceTimersByTimeAsync(5 * HOUR)
    expect(states()).toEqual({ 'a.mov': 'uploading', 'b.mov': 'uploading' })
    transport.partBehavior = () => undefined
    await vi.advanceTimersByTimeAsync(60_000)
    expect(states()).toEqual({ 'a.mov': 'done', 'b.mov': 'done' })
    expect(transport.created).toHaveLength(2)
  })

  it('is given up in the end', async () => {
    const { engine, transport, states } = make(new FakeTransport())
    transport.partBehavior = () => new TransportError('network')
    engine.add([makeFile('a.mov', 10)])
    await vi.advanceTimersByTimeAsync(13 * HOUR)
    expect(states()).toEqual({ 'a.mov': 'failed' })
  })

  it('does not count the time a laptop was asleep', async () => {
    const { engine, transport, states } = make(new FakeTransport())
    transport.partBehavior = () => new TransportError('network')
    engine.add([makeFile('a.mov', 10)])
    await settle()
    vi.setSystemTime(Date.now() + 20 * HOUR)
    await vi.advanceTimersByTimeAsync(60_000)
    expect(states()).toEqual({ 'a.mov': 'uploading' })
  })

  it('of one file alone fails that file, so that it does not hold a place', async () => {
    const { engine, transport, states } = make(new FakeTransport(), { maxFiles: 2 })
    transport.partBehavior = (id) => (id === 's1' ? new TransportError('http', { status: 503, code: 'storage_unavailable' }) : undefined)
    engine.add([makeFile('bad.jpg', 10)])
    await settle()
    for (let i = 0; i < 10; i++) {
      engine.add([makeFile(`good-${i}.jpg`, 10)])
      await vi.advanceTimersByTimeAsync(30_000)
    }
    expect(states()).toMatchObject({ 'bad.jpg': 'failed', 'good-9.jpg': 'done' })
  })

  it('is over sooner when the server itself answers with an error', async () => {
    const { engine, transport, states } = make(new FakeTransport())
    transport.partBehavior = () => new TransportError('http', { status: 500 })
    engine.add([makeFile('a.mov', 10)])
    await vi.advanceTimersByTimeAsync(10 * 60_000)
    expect(states()).toEqual({ 'a.mov': 'uploading' })
    await vi.advanceTimersByTimeAsync(10 * 60_000)
    expect(states()).toEqual({ 'a.mov': 'failed' })
  })

  it('does not send all the files after it the slow way', async () => {
    const { engine, transport, states } = make(new WholeTransport(), { maxFiles: 1 })
    transport.wholeBehavior = (name, attempt) =>
      name === 'a.jpg' && attempt <= 2 ? new TransportError('network') : { assetId: name, duplicate: false }
    engine.add([makeFile('a.jpg', 10), makeFile('b.jpg', 10)])
    await vi.advanceTimersByTimeAsync(10_000)
    expect(states()).toEqual({ 'a.jpg': 'done', 'b.jpg': 'done' })
    expect(transport.created).toHaveLength(1)
    expect(transport.whole).toEqual(['a.jpg', 'a.jpg', 'b.jpg'])
  })
})

describe('a check that has stopped on the server', () => {
  it('is started again, without sending the file again', async () => {
    const { engine, transport, states } = make(new FakeTransport())
    // The check ends only after the second time the upload was completed.
    transport.completeBehavior = (id, call) => {
      transport.seed(id, 40, [1, 2, 3, 4], call === 1 ? 'verifying' : 'complete')
      return { state: 'verifying' }
    }
    engine.add([makeFile('a.mov', 40)])
    await vi.advanceTimersByTimeAsync(50_000)
    expect(states()).toEqual({ 'a.mov': 'finishing' })
    await vi.advanceTimersByTimeAsync(20_000)
    expect(states()).toEqual({ 'a.mov': 'done' })
    expect(transport.completed).toHaveLength(2)
    expect(transport.putLog).toHaveLength(4)
  })
})

describe('after a reload', () => {
  it('an interrupted file shows what the server has of it', async () => {
    const before = make(new FakeTransport())
    before.transport.hold = true
    before.engine.add([makeFile('a.mov', 40)])
    await settle()
    const after = make(new FakeTransport(), {}, before.store)
    after.transport.seed('s1', 40, [1, 2])
    after.transport.open = [after.transport.info('s1')]
    await after.engine.restore()
    expect(after.first()).toMatchObject({ state: 'interrupted', bytesDone: 20, percent: 50, partsDone: 2 })
  })
})

describe('a file that was in the Trash', () => {
  it('is told apart from one that was in the library', async () => {
    const { engine, transport, first } = make(new WholeTransport())
    transport.wholeBehavior = () => ({ assetId: 'x', duplicate: true, restored: true })
    engine.add([makeFile('a.jpg', 10)])
    await settle()
    expect(first()).toMatchObject({ state: 'duplicate', restored: true })
    expect(engine.getSnapshot().summary).toMatchObject({ duplicate: 1, restored: 1 })
  })
})

describe('the session ends during an upload', () => {
  const user = (id: string): AuthState => ({
    status: 'signed-in',
    keys: 'ready',
    user: { id, email: `${id}@example.com`, displayName: id, role: 'member', libraryId: 'l', createdAt: '' },
  })

  /** The app shell of whoever is signed in. */
  function shell(id: string, makeEngine: () => UploadEngine) {
    const value: AuthValue = { state: user(id), refresh: async () => user(id), signOut: async () => {}, requireReauth: () => {} }
    const wrapper = ({ children }: { children: ReactNode }) => createElement(AuthContext, { value }, children)
    return renderHook(() => useUploads(true, makeEngine), { wrapper })
  }
  const run = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms))

  async function expired() {
    const t = make(new FakeTransport())
    let signedIn = false
    t.transport.partBehavior = (_id, part) => (part > 2 && !signedIn ? new TransportError('http', { status: 401 }) : undefined)
    const hook = shell('ana', () => t.engine)
    act(() => hook.result.current.addFiles([makeFile('a.mov', 40)]))
    await run(100)
    expect(t.first()).toMatchObject({ state: 'uploading', waiting: 'signin', partsDone: 2 })
    hook.unmount()
    return { ...t, signIn: () => (signedIn = true) }
  }

  it('the files wait, and go on where they were for the same person', async () => {
    const { transport, signIn, first } = await expired()
    expect(uploadsWait()).toBe(true)
    await vi.advanceTimersByTimeAsync(HOUR)
    signIn()
    const again = shell('ana', () => {
      throw new Error('a new engine would not have the files')
    })
    await run(1000)
    expect(uploadsWait()).toBe(false)
    expect(again.result.current.snapshot.items[0]).toMatchObject({ name: 'a.mov', state: 'done' })
    expect(first().state).toBe('done')
    expect(transport.created).toHaveLength(1)
    expect(transport.putLog.filter((p) => p.part <= 2)).toHaveLength(2)
  })

  it('a file that still finishes meanwhile goes into its album afterwards', async () => {
    const { engine, transport } = make(new FakeTransport())
    transport.hold = true
    engine.onFinished(() => {})() // the app shell listened, and is gone
    engine.add([makeFile('a.jpg', 10)], { albumId: 'album-1' })
    await settle()
    transport.held[0].release()
    await settle()
    const heard: string[] = []
    engine.onFinished((f) => heard.push(`${f.assetId} ${f.albumId}`))
    engine.onFinished((f) => heard.push(`twice ${f.assetId}`))
    expect(heard).toEqual(['asset-1 album-1'])
  })

  it('another person does not get them', async () => {
    const { engine, transport, signIn } = await expired()
    signIn()
    const sent = transport.putLog.length
    const other = make(new FakeTransport())
    const hook = shell('ben', () => other.engine)
    await run(10_000)
    expect(hook.result.current.snapshot.items).toEqual([])
    expect(engine.getSnapshot().items).toEqual([])
    expect(transport.putLog).toHaveLength(sent)
    expect(transport.aborted).toEqual([]) // the first person can still resume
  })

  it('signing out on purpose lets go of them', async () => {
    const { engine } = await expired()
    letGo()
    expect(uploadsWait()).toBe(false)
    expect(engine.getSnapshot().items).toEqual([])
  })
})

describe('keeping the screen on', () => {
  it('never holds two locks, and holds none afterwards', async () => {
    let held = 0
    let most = 0
    const request = vi.fn(async () => {
      most = Math.max(most, ++held)
      const lock = {
        released: false,
        release: async () => {
          if (!lock.released) held--
          lock.released = true
        },
      }
      return lock
    })
    vi.stubGlobal('navigator', { onLine: true, wakeLock: { request } })
    const hook = renderHook(({ busy }) => useKeepTabOpen(busy), { initialProps: { busy: true } })
    document.dispatchEvent(new Event('visibilitychange'))
    await act(() => vi.advanceTimersByTimeAsync(10))
    document.dispatchEvent(new Event('visibilitychange'))
    await act(() => vi.advanceTimersByTimeAsync(10))
    expect([held, most]).toEqual([1, 1])
    hook.rerender({ busy: false })
    await act(() => vi.advanceTimersByTimeAsync(10))
    expect(held).toBe(0)
  })
})
