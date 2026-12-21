import { afterEach, describe, expect, it, vi } from 'vitest'
import { INVALIDATE_MS, UsageStore, type Usage } from './usage'

const part = { originalBytes: 1, derivativeBytes: 2, totalBytes: 3, photos: 1, videos: 0, trashItems: 0, trashBytes: 0, objects: 2 }
const usage = (total: number): Usage => ({ library: { ...part, totalBytes: total }, server: null })

afterEach(() => {
  vi.useRealTimers()
})

describe('UsageStore', () => {
  it('loads once when a screen asks, and not again for the next screen', async () => {
    const fetcher = vi.fn(async () => usage(3))
    const store = new UsageStore(fetcher)
    store.ensure()
    store.ensure()
    await vi.waitFor(() => expect(store.getSnapshot().usage?.library.totalBytes).toBe(3))
    store.ensure()
    expect(fetcher).toHaveBeenCalledTimes(1)
  })

  it('refreshes after a change, once for a burst, and only when the numbers were asked for', async () => {
    vi.useFakeTimers()
    const fetcher = vi.fn(async () => usage(fetcher.mock.calls.length))
    const store = new UsageStore(fetcher)
    store.invalidate() // nobody asked yet: nothing to refresh
    await vi.advanceTimersByTimeAsync(INVALIDATE_MS * 2)
    expect(fetcher).not.toHaveBeenCalled()

    store.ensure()
    await vi.advanceTimersByTimeAsync(0)
    expect(fetcher).toHaveBeenCalledTimes(1)
    store.invalidate()
    store.invalidate()
    store.invalidate()
    await vi.advanceTimersByTimeAsync(INVALIDATE_MS)
    expect(fetcher).toHaveBeenCalledTimes(2)
    expect(store.getSnapshot().usage?.library.totalBytes).toBe(2)
  })

  it('does not refresh on focus while the numbers are fresh', async () => {
    vi.useFakeTimers()
    const fetcher = vi.fn(async () => usage(1))
    const store = new UsageStore(fetcher)
    store.ensure()
    await vi.advanceTimersByTimeAsync(0)
    store.refresh(30_000)
    await vi.advanceTimersByTimeAsync(0)
    expect(fetcher).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(31_000)
    store.refresh(30_000)
    await vi.advanceTimersByTimeAsync(0)
    expect(fetcher).toHaveBeenCalledTimes(2)
  })

  it('keeps the last numbers when a refresh fails, and reports an error only when there are none', async () => {
    const fetcher = vi.fn<() => Promise<Usage>>().mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce(usage(5)).mockRejectedValue(new Error('offline'))
    const store = new UsageStore(fetcher)
    store.ensure()
    await vi.waitFor(() => expect(store.getSnapshot().error).toBe(true))
    store.ensure()
    await vi.waitFor(() => expect(store.getSnapshot().usage?.library.totalBytes).toBe(5))
    expect(store.getSnapshot().error).toBe(false)
    store.refresh()
    await vi.waitFor(() => expect(fetcher).toHaveBeenCalledTimes(3))
    await vi.waitFor(() => expect(store.getSnapshot().loading).toBe(false))
    expect(store.getSnapshot().usage?.library.totalBytes).toBe(5)
    expect(store.getSnapshot().error).toBe(false)
  })
})
