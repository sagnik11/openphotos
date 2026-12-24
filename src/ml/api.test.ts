import { afterEach, describe, expect, it, vi } from 'vitest'
import { mockServer } from '../test/server'
import { changeServer, refreshMl } from './api'
import { mlState, searchWorks } from './state'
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
