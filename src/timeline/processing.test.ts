import { renderHook } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { previewCode, uuidBytes, type PreviewState } from './format'
import { useProcessingBatch } from './processing'
import { TimelineSnapshot } from './snapshot'

const id = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`

function list(states: Record<number, PreviewState>) {
  const entries = Object.entries(states)
  const ids = new Uint8Array(16 * entries.length)
  entries.forEach(([n], i) => uuidBytes(id(Number(n)), ids, 16 * i))
  const flags = Uint8Array.from(entries, ([, state]) => previewCode(state))
  return new TimelineSnapshot(ids, new Float64Array(entries.length), new Uint16Array(entries.length), flags, new Uint32Array(entries.length))
}

describe('useProcessingBatch', () => {
  it('counts what is done of what was processing, photos that join meanwhile, and ends when none is left', () => {
    const source = {}
    const { result, rerender } = renderHook(({ snapshot }) => useProcessingBatch(snapshot, source), {
      initialProps: { snapshot: list({ 1: 'pending', 2: 'pending', 3: 'ready' }) },
    })
    expect(result.current).toEqual({ done: 0, total: 2 })
    // One is ready, one more was uploaded; a failed photo is done too.
    rerender({ snapshot: list({ 1: 'ready', 2: 'pending', 3: 'ready', 4: 'pending' }) })
    expect(result.current).toEqual({ done: 1, total: 3 })
    rerender({ snapshot: list({ 1: 'ready', 2: 'failed', 3: 'ready', 4: 'pending' }) })
    expect(result.current).toEqual({ done: 2, total: 3 })
    rerender({ snapshot: list({ 1: 'ready', 2: 'failed', 3: 'ready', 4: 'ready' }) })
    expect(result.current).toBeNull()
    // The next upload is a new count.
    rerender({ snapshot: list({ 1: 'ready', 5: 'pending' }) })
    expect(result.current).toEqual({ done: 0, total: 1 })
  })

  it('starts again for another list', () => {
    const { result, rerender } = renderHook(({ snapshot, source }) => useProcessingBatch(snapshot, source), {
      initialProps: { snapshot: list({ 1: 'pending', 2: 'pending' }), source: 'all' },
    })
    rerender({ snapshot: list({ 1: 'pending' }), source: 'favorites' })
    expect(result.current).toEqual({ done: 0, total: 1 })
  })
})
