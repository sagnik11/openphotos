import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api/http'
import { AlbumAdds, type AlbumAddDeps } from './albumAdds'

class MemoryStorage {
  data = new Map<string, string>()
  getItem(key: string) {
    return this.data.get(key) ?? null
  }
  setItem(key: string, value: string) {
    this.data.set(key, value)
  }
  removeItem(key: string) {
    this.data.delete(key)
  }
}

function setup(over: Partial<AlbumAddDeps> = {}) {
  const storage = new MemoryStorage()
  const sent: Array<{ albumId: string; ids: string[] }> = []
  const deps = {
    userId: 'u1',
    storage,
    delayMs: 100,
    retryBaseMs: 1_000,
    send: vi.fn(async (albumId: string, ids: string[]) => {
      sent.push({ albumId, ids })
      return ids.length
    }),
    albumExists: vi.fn(async () => true),
    onAdded: vi.fn(),
    onDropped: vi.fn(),
    ...over,
  } satisfies AlbumAddDeps
  return { adds: new AlbumAdds(deps), deps, storage, sent }
}

const run = (ms = 0) => vi.advanceTimersByTimeAsync(ms)

beforeEach(() => {
  vi.useFakeTimers()
})
afterEach(() => {
  vi.useRealTimers()
})

describe('AlbumAdds', () => {
  it('sends the files finishing close together in one request, a moment after the last', async () => {
    const { adds, sent, deps } = setup()
    for (const id of ['a', 'b', 'c']) {
      adds.enqueue('al1', id)
      await run(50)
    }
    expect(sent).toEqual([])
    expect(adds.pendingFor('al1')).toBe(3)
    await run(100)
    expect(sent).toEqual([{ albumId: 'al1', ids: ['a', 'b', 'c'] }])
    expect(deps.onAdded).toHaveBeenCalledWith('al1', 3)
    expect(adds.pendingFor('al1')).toBe(0)
  })

  it('sends a 500-file upload in chunks, not one request per file', async () => {
    const { adds, sent } = setup({ chunk: 200 })
    for (let i = 0; i < 500; i++) adds.enqueue('al1', `a${i}`)
    await run(200)
    expect(sent.map((s) => s.ids.length)).toEqual([200, 200, 100])
    expect(new Set(sent.flatMap((s) => s.ids)).size).toBe(500)
  })

  it('keeps the queue in storage, per user, and sends it on the next start', async () => {
    const first = setup()
    first.adds.enqueue('al1', 'a')
    first.adds.enqueue('al2', 'b')
    expect(JSON.parse(first.storage.getItem('openphotos.albumAdds.u1')!)).toEqual({ al1: ['a'], al2: ['b'] })
    first.adds.dispose() // the page closed before the request

    const sent: string[][] = []
    const again = new AlbumAdds({
      userId: 'u1',
      storage: first.storage,
      send: async (_album, ids) => {
        sent.push(ids)
        return ids.length
      },
      albumExists: async () => true,
      onAdded: () => {},
      onDropped: () => {},
    })
    await run(0)
    expect(sent).toEqual([['a'], ['b']])
    expect(first.storage.getItem('openphotos.albumAdds.u1')).toBeNull()
    again.dispose()
  })

  it('retries after a network error or a 5xx, with back-off and Retry-After', async () => {
    let calls = 0
    const { adds, deps } = setup({
      send: vi.fn(async (_album: string, ids: string[]) => {
        calls++
        if (calls === 1) throw new ApiError({})
        if (calls === 2) throw new ApiError({ status: 503, retryAfterMs: 5_000 })
        return ids.length
      }),
    })
    adds.enqueue('al1', 'a')
    await run(100)
    expect(calls).toBe(1)
    await run(1_000)
    expect(calls).toBe(2)
    await run(4_000)
    expect(calls).toBe(2) // Retry-After: 5 s
    await run(1_000)
    expect(calls).toBe(3)
    expect(deps.onAdded).toHaveBeenCalledWith('al1', 1)
    expect(adds.pendingFor('al1')).toBe(0)
  })

  it('drops the album when the user may no longer add to it (403), and says so', async () => {
    const { adds, deps } = setup({ send: vi.fn(async () => Promise.reject(new ApiError({ status: 403, code: 'read_only' }))) })
    adds.enqueue('al1', 'a')
    adds.enqueue('al1', 'b')
    await run(100)
    expect(deps.onDropped).toHaveBeenCalledWith('al1', 'readOnly', 2)
    expect(adds.pendingFor('al1')).toBe(0)
  })

  it('drops the album when it is gone (404 and the album answers 404)', async () => {
    const { adds, deps } = setup({
      send: vi.fn(async () => Promise.reject(new ApiError({ status: 404, code: 'not_found' }))),
      albumExists: vi.fn(async () => false),
    })
    adds.enqueue('al1', 'a')
    await run(100)
    expect(deps.onDropped).toHaveBeenCalledWith('al1', 'gone', 1)
  })

  it('skips an asset that is no longer in the library and adds the rest', async () => {
    const sent: string[][] = []
    const { adds, deps } = setup({
      send: vi.fn(async (_album: string, ids: string[]) => {
        if (ids.includes('gone')) throw new ApiError({ status: 404, code: 'not_found' })
        sent.push(ids)
        return ids.length
      }),
    })
    for (const id of ['a', 'b', 'gone', 'c']) adds.enqueue('al1', id)
    await run(100)
    expect(sent.flat().sort()).toEqual(['a', 'b', 'c'])
    expect(deps.onDropped).not.toHaveBeenCalled()
    expect(adds.pendingFor('al1')).toBe(0)
  })

  it('queues an id once', async () => {
    const { adds, sent } = setup()
    adds.enqueue('al1', 'a')
    adds.enqueue('al1', 'a')
    await run(100)
    expect(sent).toEqual([{ albumId: 'al1', ids: ['a'] }])
  })
})
