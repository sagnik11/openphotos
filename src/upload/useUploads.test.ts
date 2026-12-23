import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { UploadEngine, type UploadInput } from './engine'
import { FakeHasher, FakeTransport, makeFile } from './fakes'
import { MemoryQueueStore } from './queueStore'
import { useUploads } from './useUploads'

const wait = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms))

/** A dropped video that has no bytes yet, and has some when the browser is asked again. */
const late = (name: string): UploadInput => ({
  file: new File([], name, { type: 'video/mp4' }),
  reread: async () => new File([new Uint8Array(20)], name, { type: 'video/mp4' }),
})
const stillEmpty = (name: string) => new File([], name, { type: 'video/mp4' })
const document = (name: string) => new File(['x'], name, { type: 'text/plain' })

function setup() {
  const transport = new FakeTransport()
  transport.hold = true
  const engine = new UploadEngine({ transport, hasher: new FakeHasher(), store: new MemoryQueueStore(), options: { checkBatchMs: 0 }, online: true })
  const makeEngine = () => engine
  const hook = renderHook(({ enabled }) => useUploads(enabled, makeEngine), { initialProps: { enabled: true } })
  const names = () => engine.getSnapshot().items.map((i) => i.name)
  const skipped = () => hook.result.current.notice?.skipped.map((s) => s.name)
  return { hook, names, skipped, add: (inputs: UploadInput[]) => act(() => hook.result.current.addFiles(inputs)) }
}

beforeEach(() => {
  vi.useFakeTimers()
})
afterEach(() => {
  vi.useRealTimers()
})

describe('files that are looked at again because they were empty', () => {
  it('are queued once they have bytes, and the first skipped files stay named', async () => {
    const { add, names, skipped } = setup()
    add([makeFile('a.jpg', 40), document('notes.txt'), late('b.mp4')])
    expect(names()).toEqual(['a.jpg'])
    await wait(3000)
    expect(names()).toEqual(['a.jpg', 'b.mp4'])
    expect(skipped()).toEqual(['notes.txt'])
  })

  it('are not queued after "Cancel all"', async () => {
    const { hook, add, names } = setup()
    add([makeFile('a.jpg', 40), late('b.mp4')])
    act(() => hook.result.current.actions!.cancelAll())
    await wait(3000)
    expect(names()).toEqual([])

    add([late('c.mp4')]) // what is added afterwards is
    await wait(3000)
    expect(names()).toEqual(['c.mp4'])
  })

  it('are not queued in an engine that is no longer used', async () => {
    const { hook, add, names } = setup()
    add([late('b.mp4')])
    hook.rerender({ enabled: false })
    await wait(3000)
    expect(names()).toEqual([])
  })

  it('do not bring back the skipped files of an earlier batch', async () => {
    const { add, names, skipped } = setup()
    add([stillEmpty('b.mp4')])
    await wait(3000)
    expect(skipped()).toEqual(['b.mp4'])
    add([late('b.mp4')])
    await wait(3000)
    expect(names()).toEqual(['b.mp4'])
    expect(skipped()).toEqual([])
  })
})
