/**
 * The layout benchmark (OP-034): 100 000 items laid out by the code the worker runs (`createLayoutHandler`), under a
 * stated budget on a GitHub-hosted runner. Each figure is the best of a few runs, to keep a noisy runner from failing
 * the build; the budgets are three to four times what a laptop measures (docs/design/timeline.md has the numbers).
 */
import { describe, expect, it } from 'vitest'
import { columns, layoutProblems, syntheticLibrary } from '../test/timeline'
import { encodeIndex, payloadSize, FLAG_VIDEO } from './format'
import { TimelineIndexStore } from './indexStore'
import { MAX_ROW_RATIO, type LayoutOptions, type LayoutResult } from './layout'
import { createLayoutHandler, type LayoutRequest } from './protocol'

const N = 100_000

type WithoutId = { [K in LayoutRequest['op']]: Omit<Extract<LayoutRequest, { op: K }>, 'id'> }[LayoutRequest['op']]

/** Budgets in ms on CI hardware. */
export const BUDGET = { full: 500, month: 500, year: 300, patch: 50, decode: 100 }

function best<T>(runs: number, fn: () => T): { ms: number; value: T } {
  let ms = Number.POSITIVE_INFINITY
  let value!: T
  for (let i = 0; i < runs; i++) {
    const started = performance.now()
    value = fn()
    ms = Math.min(ms, performance.now() - started)
  }
  return { ms, value }
}

describe('layout benchmark, 100 000 items', () => {
  const entries = syntheticLibrary(N)
  const payload = encodeIndex(entries, 1)
  const day: LayoutOptions = { width: 1440, targetRowHeight: 180, mode: 'day' }

  it('decodes the index payload', () => {
    expect(payload.byteLength).toBe(payloadSize(N, entries.filter((e) => e.flags & FLAG_VIDEO).length))
    expect(payload.byteLength).toBeLessThan(3_000_000)
    const { ms, value } = best(5, () => TimelineIndexStore.fromPayload(payload))
    expect(value.count).toBe(N)
    console.info(`timeline: decode ${N} items (${payload.byteLength} bytes) in ${ms.toFixed(1)} ms`)
    expect(ms).toBeLessThan(BUDGET.decode)
  })

  it('lays out, re-lays out on resize and mode change, and patches one item', () => {
    const { keys, aspects } = columns(entries)
    let id = 0
    const run = (handle: ReturnType<typeof createLayoutHandler>, request: WithoutId) => {
      const { reply } = handle({ ...request, id: ++id } as LayoutRequest)
      if (!reply.ok) throw new Error(reply.message)
      return reply.result as LayoutResult
    }
    const cold = best(3, () => {
      const handle = createLayoutHandler()
      run(handle, { op: 'load', keys, aspects })
      return { handle, result: run(handle, { op: 'layout', options: day }) }
    })
    const handle = cold.value.handle
    expect(layoutProblems(cold.value.result, N, 180 * MAX_ROW_RATIO)).toEqual([])
    const resize = best(3, () => run(handle, { op: 'layout', options: { ...day, width: 1024 } }))
    const month = best(3, () => run(handle, { op: 'layout', options: { ...day, mode: 'month', targetRowHeight: 110 } }))
    const year = best(3, () => run(handle, { op: 'layout', options: { ...day, mode: 'year', targetRowHeight: 64 } }))
    run(handle, { op: 'layout', options: day })
    const middle = Math.floor(N / 2)
    const insert = best(5, () =>
      run(handle, { op: 'patch', ops: [{ type: 'insert', position: middle, key: entries[middle].key, aspect: entries[middle].aspect }] }),
    )
    const remove = best(5, () => run(handle, { op: 'patch', ops: [{ type: 'remove', position: middle }] }))
    expect(remove.value.count).toBe(N)
    const groups = cold.value.result.groupKey.length
    const rows = cold.value.result.rowTop.length
    console.info(
      `timeline: ${N} items, ${groups} day groups, ${rows} rows: day layout ${cold.ms.toFixed(1)} ms ` +
        `(load + layout), resize ${resize.ms.toFixed(1)} ms, month ${month.ms.toFixed(1)} ms, year ${year.ms.toFixed(1)} ms, ` +
        `insert one ${insert.ms.toFixed(1)} ms, remove one ${remove.ms.toFixed(1)} ms`,
    )
    expect(cold.ms).toBeLessThan(BUDGET.full)
    expect(resize.ms).toBeLessThan(BUDGET.full)
    expect(month.ms).toBeLessThan(BUDGET.month)
    expect(year.ms).toBeLessThan(BUDGET.year)
    expect(insert.ms).toBeLessThan(BUDGET.patch)
    expect(remove.ms).toBeLessThan(BUDGET.patch)
  })
})
