import { renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mockServer } from '../test/server'
import { changeServer, refreshMl, useMlProgress } from './api'
import { mlState, searchWorks, textWorks } from './state'
import type { MlAnswer, MlFeature } from './types'

const feature: MlFeature = { available: true, on: true, state: 'idle', done: 1, total: 1, failed: 0, costSoFarUsd: null, costEstimateUsd: null, secondsLeft: null }
const answer = (over: Partial<MlFeature> = {}): MlAnswer => ({ search: { ...feature, ...over }, people: { ...feature, onForMe: true }, notice: { version: 1, answered: true } })

afterEach(() => {
  mlState.forget()
  vi.restoreAllMocks()
})

describe('the state of smart search', () => {
  it('is absent on a server without the routes, and unknown while there is no answer', async () => {
    const server = mockServer({ 'GET /api/ml': { status: 503 } })
    await expect(refreshMl()).rejects.toMatchObject({ status: 503 })
    expect(mlState.get().status).toBe('unknown')
    server.routes['GET /api/ml'] = { status: 404 }
    await refreshMl()
    expect(mlState.get().status).toBe('absent')
  })

  it('works for a member, who is not told the switch of the owner', async () => {
    const server = mockServer({ 'GET /api/ml': { body: answer({ on: null }) } })
    await refreshMl()
    expect(searchWorks(mlState.get())).toBe(true)
    server.routes['GET /api/ml'] = { body: answer({ on: null, state: 'off' }) }
    await refreshMl()
    expect(searchWorks(mlState.get())).toBe(false)
  })

  it('keeps the text in photos when only the search for what looks alike was refused', () => {
    mlState.know({ ...answer(), text: feature })
    mlState.searchOff(false)
    expect([searchWorks(mlState.get()), textWorks(mlState.get())]).toEqual([false, true])
    mlState.searchOff(true)
    expect(textWorks(mlState.get())).toBe(false)
  })

  it('shows a switch at once and puts it back when the server refuses', async () => {
    const server = mockServer({ 'GET /api/ml': { body: answer() }, 'PUT /api/ml/server': { status: 503 } })
    await refreshMl()
    const refused = changeServer({ search: false })
    expect(searchWorks(mlState.get())).toBe(false)
    await expect(refused).rejects.toMatchObject({ status: 503 })
    expect(searchWorks(mlState.get())).toBe(true)
    // An answer without a body: the state is asked for.
    server.routes['PUT /api/ml/server'] = { status: 204 }
    server.routes['GET /api/ml'] = { body: answer({ on: false, state: 'off' }) }
    await changeServer({ search: false })
    expect(mlState.get().answer?.search.state).toBe('off')
  })
})

describe('the progress on screen', () => {
  let visible: DocumentVisibilityState = 'visible'
  const look = (now: DocumentVisibilityState) => {
    visible = now
    document.dispatchEvent(new Event('visibilitychange'))
  }
  const later = (ms: number) => vi.advanceTimersByTimeAsync(ms)

  beforeEach(() => {
    visible = 'visible'
    vi.useFakeTimers()
    vi.spyOn(document, 'visibilityState', 'get').mockImplementation(() => visible)
  })
  afterEach(() => void vi.useRealTimers())

  async function known(over: Partial<MlFeature> = {}) {
    const server = mockServer({ 'GET /api/ml': { body: answer(over) } })
    await refreshMl()
    server.calls.length = 0
    return server
  }

  it('finds out that the server has begun, slowly, and then keeps up with it', async () => {
    const server = await known()
    renderHook(() => useMlProgress(5_000, 25_000))
    await later(24_000)
    expect(server.calls).toHaveLength(0)
    server.routes['GET /api/ml'] = { body: answer({ state: 'indexing', done: 3, total: 23 }) }
    await later(1_000)
    expect(server.calls).toHaveLength(1)
    expect(mlState.get().answer?.search).toMatchObject({ done: 3, total: 23 })
    await later(10_000)
    expect(server.calls).toHaveLength(3)
  })

  it('asks at once when the uploads are through and when the tab is looked at again', async () => {
    const server = await known()
    const { rerender, unmount } = renderHook(({ uploading }) => useMlProgress(5_000, 25_000, uploading), { initialProps: { uploading: false } })
    rerender({ uploading: true })
    await later(0)
    expect(server.calls).toHaveLength(0)
    rerender({ uploading: false })
    await later(0)
    expect(server.calls).toHaveLength(1)
    look('hidden')
    await later(120_000)
    expect(server.calls).toHaveLength(1)
    look('visible')
    await later(0)
    expect(server.calls).toHaveLength(2)
    unmount()
    look('visible')
    await later(120_000)
    expect(server.calls).toHaveLength(2)
  })

  it('asks for nothing more on a page that did not say so, nor before the first answer', async () => {
    const server = await known()
    const { rerender, unmount } = renderHook(({ uploading }) => useMlProgress(5_000, null, uploading), { initialProps: { uploading: true } })
    rerender({ uploading: false })
    look('visible')
    await later(120_000)
    expect(server.calls).toHaveLength(0)
    unmount()
    mlState.forget()
    const account = renderHook(({ uploading }) => useMlProgress(5_000, 25_000, uploading), { initialProps: { uploading: true } })
    account.rerender({ uploading: false })
    look('visible')
    await later(120_000)
    expect(server.calls).toHaveLength(0)
  })
})
