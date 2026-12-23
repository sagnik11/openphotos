import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { FacetsAnswer } from '../filters/facets'
import { FACETS_DEBOUNCE_MS, useFacets } from '../filters/facets'
import { UsageStore } from '../storage/usage'
import { UsageContext, useUsage } from '../storage/useUsage'
import { afterFirstPictures, FIRST_PICTURES_MS, forgetPictures, picturesShown } from './firstPictures'

beforeEach(() => {
  vi.useFakeTimers()
  forgetPictures()
})
afterEach(() => void vi.useRealTimers())

describe('what can wait for the first pictures', () => {
  it('runs once they are there, and at once from then on', () => {
    const run = vi.fn()
    afterFirstPictures(run)
    expect(run).not.toHaveBeenCalled()
    picturesShown()
    expect(run).toHaveBeenCalledTimes(1)
    vi.advanceTimersByTime(FIRST_PICTURES_MS)
    expect(run).toHaveBeenCalledTimes(1)
    afterFirstPictures(run)
    expect(run).toHaveBeenCalledTimes(2)
  })

  it('does not wait for ever, and can be called off', () => {
    const run = vi.fn()
    const off = vi.fn()
    afterFirstPictures(run)
    afterFirstPictures(off)()
    vi.advanceTimersByTime(FIRST_PICTURES_MS)
    expect(run).toHaveBeenCalledTimes(1)
    expect(off).not.toHaveBeenCalled()
    // A page without pictures waits once, not for every request.
    afterFirstPictures(run)
    expect(run).toHaveBeenCalledTimes(2)
  })

  it('the filter counts wait', () => {
    const fetchFacets = vi.fn(() => new Promise<FacetsAnswer>(() => {}))
    const body = { favorite: true }
    const { result } = renderHook(() => useFacets(body, fetchFacets))
    act(() => void vi.advanceTimersByTime(FACETS_DEBOUNCE_MS * 2))
    expect(result.current.busy).toBe(true)
    expect(fetchFacets).not.toHaveBeenCalled()
    act(() => {
      picturesShown()
      vi.advanceTimersByTime(FACETS_DEBOUNCE_MS)
    })
    expect(fetchFacets).toHaveBeenCalledTimes(1)
  })

  it('the storage meter of the sidebar waits, a page about storage does not', () => {
    const store = { subscribe: () => () => {}, getSnapshot: () => idle, ensure: vi.fn() }
    const idle = { usage: null, loading: false, error: false }
    const wrapper = ({ children }: { children: React.ReactNode }) => <UsageContext.Provider value={store as unknown as UsageStore}>{children}</UsageContext.Provider>
    renderHook(() => useUsage({ late: true }), { wrapper })
    expect(store.ensure).not.toHaveBeenCalled()
    picturesShown()
    expect(store.ensure).toHaveBeenCalledTimes(1)
    forgetPictures()
    renderHook(() => useUsage(), { wrapper })
    expect(store.ensure).toHaveBeenCalledTimes(2)
  })
})
