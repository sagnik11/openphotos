import { afterEach, describe, expect, it } from 'vitest'
import { columns, layoutProblems, prng, syntheticLibrary } from '../test/timeline'
import { keyFromIso, quantizeAspect, type IndexEntry } from './format'
import { civilFromDays, dayOf, groupParts } from './groups'
import {
  BULK_PATCH,
  LayoutEngine,
  MAX_ROW_RATIO,
  MIN_ASPECT,
  MIN_ROW_RATIO,
  type LayoutOptions,
  type LayoutResult,
  type PatchOp,
} from './layout'
import { createLayoutHandler } from './protocol'
import { TimelineLayoutClient } from './layoutClient'
import { groupAtY, monthAtY, rowsIn, tileRect, tilesOfRows } from './viewport'

const DAY: LayoutOptions = { width: 1200, targetRowHeight: 180, mode: 'day', gap: 4, headerHeight: 48, groupGap: 16 }

function laidOut(entries: readonly IndexEntry[], options: LayoutOptions = DAY): LayoutResult {
  const engine = new LayoutEngine()
  const { keys, aspects } = columns(entries)
  engine.load(keys, aspects)
  return engine.setOptions(options)
}

const entry = (key: string, w: number | null, h: number | null, n = 0): IndexEntry => ({
  id: `00000000-0000-0000-0000-${n.toString(16).padStart(12, '0')}`,
  key: keyFromIso(key),
  aspect: quantizeAspect(w, h),
  color: 0,
  flags: 0,
  durationMs: 0,
})

/** Entries of one day, newest first, with the given aspect ratios (width per height 1000). */
const sameDay = (ratios: (number | null)[], day = '2024-12-14'): IndexEntry[] =>
  ratios.map((r, i) =>
    entry(`${day}T${String(23 - Math.floor(i / 60)).padStart(2, '0')}:${String(59 - (i % 60)).padStart(2, '0')}:00`, r === null ? null : Math.round(r * 1000), r === null ? null : 1000, i),
  )

const arrays = (r: LayoutResult) => {
  const { version: _v, options: _o, ...rest } = r
  return Object.fromEntries(Object.entries(rest).map(([k, v]) => [k, ArrayBuffer.isView(v) ? Array.from(v as ArrayLike<number>) : v]))
}

describe('justified rows', () => {
  it('puts every tile in exactly one row and fills every full row to the width', () => {
    const entries = syntheticLibrary(3000)
    for (const width of [360, 1200, 2560]) {
      for (const targetRowHeight of [110, 180, 240]) {
        const r = laidOut(entries, { ...DAY, width, targetRowHeight })
        expect(layoutProblems(r, entries.length, targetRowHeight * MAX_ROW_RATIO)).toEqual([])
      }
    }
  })

  it('keeps full rows near the target height', () => {
    const entries = syntheticLibrary(3000, 7)
    const r = laidOut(entries)
    const heights: number[] = []
    for (let row = 0; row < r.rowTop.length; row++) {
      const group = r.rowGroup[row]
      if (row === r.groupFirstRow[group] + r.groupRowCount[group] - 1) continue
      heights.push(r.rowHeight[row])
    }
    expect(Math.min(...heights)).toBeGreaterThanOrEqual(Math.floor(180 * MIN_ROW_RATIO))
    expect(Math.max(...heights)).toBeLessThanOrEqual(Math.ceil(180 * MAX_ROW_RATIO))
    const mean = heights.reduce((a, b) => a + b, 0) / heights.length
    expect(Math.abs(mean - 180)).toBeLessThan(25)
  })

  it('keeps the target height on a short last row, left-aligned', () => {
    const r = laidOut(sameDay([1.5, 1.5]))
    expect(r.rowTop.length).toBe(1)
    expect(r.rowHeight[0]).toBe(180)
    expect(r.tileX[0]).toBe(0)
    expect(r.tileWidth[0]).toBe(270)
    expect(r.tileX[1]).toBe(274)
    expect(r.tileX[1] + r.tileWidth[1]).toBeLessThan(1200)
  })

  it('fills the last row when it has nearly enough items', () => {
    // 8 landscape tiles at 180 px would be 2160 + 28 px wide: two full rows of four at 198 px.
    const r = laidOut(sameDay(Array(8).fill(1.5)))
    expect(layoutProblems(r, 8, 180 * MAX_ROW_RATIO)).toEqual([])
    const lastRow = r.rowTop.length - 1
    const last = r.rowFirst[lastRow] + r.rowCount[lastRow] - 1
    expect(r.rowTop.length).toBe(2)
    expect(r.tileX[last] + r.tileWidth[last]).toBe(1200)
    expect(r.rowHeight[lastRow]).toBe(198)
  })

  it('treats unknown sizes as squares and lays them out again when the size arrives', () => {
    const engine = new LayoutEngine()
    const entries = sameDay([null, 1.5, 1.5])
    const { keys, aspects } = columns(entries)
    engine.load(keys, aspects)
    const before = engine.setOptions(DAY)
    expect(before.tileWidth[0]).toBe(180)
    const after = engine.apply([{ type: 'update', position: 0, key: entries[0].key, aspect: quantizeAspect(3, 4) }])!
    expect(after.tileWidth[0]).toBe(135)
  })

  it('crops very tall pictures to 1:4 and fits panoramas into one row', () => {
    const tall = laidOut(sameDay(Array(30).fill(0.05)))
    expect(layoutProblems(tall, 30, 180 * MAX_ROW_RATIO)).toEqual([])
    for (let t = 0; t < 30; t++) {
      const height = tall.rowHeight[tall.tileRow[t]]
      expect(tall.tileWidth[t] / height).toBeGreaterThan(MIN_ASPECT * 0.9)
    }
    // A 10:1 panorama between normal frames: alone in a full-width row no lower than MIN_ROW_RATIO.
    const pano = laidOut(sameDay([1.5, 1.5, 1.5, 10, 1.5, 1.5, 1.5, 1.5, 1.5]))
    expect(layoutProblems(pano, 9, 180 * MAX_ROW_RATIO)).toEqual([])
    const row = pano.tileRow[3]
    expect(pano.rowCount[row]).toBe(1)
    expect(pano.tileWidth[3]).toBe(1200)
    expect(pano.rowHeight[row]).toBeGreaterThanOrEqual(Math.floor(180 * MIN_ROW_RATIO))
    // A 256:1 strip and a narrow screen.
    const strip = laidOut(sameDay([256, 1]), { ...DAY, width: 320 })
    expect(layoutProblems(strip, 2, 180 * MAX_ROW_RATIO)).toEqual([])
    expect(strip.tileWidth[0]).toBe(320)
  })

  it('caps a row of only tall pictures at the maximum height', () => {
    // Two 1:4 pictures on a wide screen: as a full row they would be 2400 px tall.
    const r = laidOut([...sameDay([0.25, 0.25]), ...sameDay([1.5], '2024-12-13')])
    expect(r.groupKey.length).toBe(2)
    expect(r.rowHeight[0]).toBe(180) // last row of its day: target height
    const capped = laidOut(sameDay([0.25, 0.25, 1.5, 1.5, 1.5, 1.5, 1.5, 1.5, 1.5]), { ...DAY, width: 4000 })
    expect(layoutProblems(capped, 9, 180 * MAX_ROW_RATIO)).toEqual([])
  })

  it('is deterministic', () => {
    const entries = syntheticLibrary(2000, 3)
    expect(arrays(laidOut(entries))).toEqual(arrays(laidOut(entries)))
  })

  it('handles an empty index and a zero width', () => {
    const empty = laidOut([])
    expect(empty.count).toBe(0)
    expect(empty.totalHeight).toBe(0)
    expect(empty.monthKey.length).toBe(0)
    const narrow = laidOut(sameDay([1.5, 1.5, 1.5]), { ...DAY, width: 0 })
    expect(narrow.count).toBe(3)
    expect(narrow.rowTop.length).toBeGreaterThan(0)
  })
})

describe('groups', () => {
  const originalTz = process.env.TZ
  afterEach(() => {
    process.env.TZ = originalTz
  })

  // takenAt.local is the wall clock where the photo was taken (server/README.md, "Capture date"): no zone applies.
  const newYear = [
    entry('2025-01-01T23:59:59.999999', 3, 2, 1), // New York, last microsecond of the day
    entry('2025-01-01T00:10:00', 3, 2, 2), // New York, 10 past midnight (05:10 UTC)
    entry('2024-12-31T23:30:00', 3, 2, 3), // Tokyo, half past eleven (14:30 UTC)
    entry('2024-12-31T00:00:00', 3, 2, 4), // midnight exactly starts the day
    entry('2024-12-30T23:59:59.999999', 3, 2, 5),
  ]

  it('groups by the wall-clock day, month and year whatever the viewer\'s time zone', () => {
    const results: unknown[] = []
    for (const tz of ['UTC', 'Asia/Tokyo', 'America/New_York', 'Pacific/Kiritimati', 'Pacific/Pago_Pago']) {
      process.env.TZ = tz
      const day = laidOut(newYear)
      const month = laidOut(newYear, { ...DAY, mode: 'month' })
      const year = laidOut(newYear, { ...DAY, mode: 'year', targetRowHeight: 64 })
      const parts = (r: LayoutResult, mode: 'day' | 'month' | 'year') =>
        Array.from(r.groupKey, (k, g) => ({ ...groupParts(k, mode), count: r.groupCount[g] }))
      results.push([parts(day, 'day'), parts(month, 'month'), parts(year, 'year')])
    }
    expect(results[0]).toEqual([
      [
        { year: 2025, month: 1, day: 1, count: 2 },
        { year: 2024, month: 12, day: 31, count: 2 },
        { year: 2024, month: 12, day: 30, count: 1 },
      ],
      [
        { year: 2025, month: 1, count: 2 },
        { year: 2024, month: 12, count: 3 },
      ],
      [
        { year: 2025, count: 2 },
        { year: 2024, count: 3 },
      ],
    ])
    for (const r of results) expect(r).toEqual(results[0])
  })

  it('converts day ordinals like the calendar, before 1970 and across leap years', () => {
    for (const iso of ['1970-01-01', '1969-12-31', '1900-02-28', '1900-03-01', '2000-02-29', '2024-02-29', '1890-06-01', '2399-12-31']) {
      const [y, m, d] = iso.split('-').map(Number)
      expect(civilFromDays(dayOf(keyFromIso(`${iso}T12:00:00`)))).toEqual([y, m, d])
    }
  })

  it('lays out headers and a month table for the scrubber', () => {
    const entries = syntheticLibrary(2000, 11)
    const r = laidOut(entries)
    expect(r.groupTop[0]).toBe(0)
    expect(r.rowTop[0]).toBe(48)
    // Months: in order, newest first, counts add up, each starts at its first day's group.
    let total = 0
    for (let m = 0; m < r.monthKey.length; m++) {
      total += r.monthCount[m]
      if (m > 0) {
        expect(r.monthKey[m]).toBeLessThan(r.monthKey[m - 1])
        expect(r.monthTop[m]).toBeGreaterThan(r.monthTop[m - 1])
      }
      const group = groupAtY(r, r.monthTop[m])
      expect(r.groupTop[group]).toBe(r.monthTop[m])
      const { year, month } = groupParts(r.groupKey[group], 'day')
      expect(year * 12 + month! - 1).toBe(r.monthKey[m])
    }
    expect(total).toBe(entries.length)
    const months = laidOut(entries, { ...DAY, mode: 'month' })
    expect(Array.from(months.monthKey)).toEqual(Array.from(r.monthKey))
    expect(Array.from(months.monthCount)).toEqual(Array.from(r.monthCount))
    expect(Array.from(months.monthTop)).toEqual(Array.from(months.groupTop))
  })

  it('flat mode: one run of justified rows over every day, no headers and no months', () => {
    // Name order: the dates jump back and forth.
    const entries = [...sameDay([1.5, 0.7, 1.5, 1.5], '2024-12-14'), ...sameDay([1.5, 1.8, 1.5], '2020-01-02'), ...sameDay([1.5, 1.5, 0.7], '2023-03-04')]
    const r = laidOut(entries, { ...DAY, mode: 'flat', headerHeight: 0, groupGap: 0 })
    expect(Array.from(r.groupCount)).toEqual([entries.length])
    expect(r.monthKey.length).toBe(0)
    expect(r.rowTop[0]).toBe(0)
    expect(layoutProblems(r, entries.length, DAY.targetRowHeight * MAX_ROW_RATIO)).toEqual([])
  })

  it('year mode: square tiles filling the width, a new row for each month', () => {
    const entries = syntheticLibrary(1500, 5)
    const r = laidOut(entries, { ...DAY, mode: 'year', targetRowHeight: 64 })
    const cols = Math.floor((1200 + 4) / (64 + 4))
    for (let row = 0; row < r.rowTop.length; row++) {
      expect(r.rowCount[row]).toBeLessThanOrEqual(cols)
      expect(Math.abs(r.rowHeight[row] - r.tileWidth[r.rowFirst[row]])).toBeLessThanOrEqual(1)
    }
    expect(layoutProblems(r, entries.length, Number.NaN).filter((p) => !p.includes('does not fill'))).toEqual([])
    // A month never shares a row with another, and every month starts a row.
    for (let m = 0; m < r.monthKey.length; m++) {
      const [first] = rowsIn(r, r.monthTop[m], r.monthTop[m] + 1)
      expect(r.rowTop[first]).toBe(r.monthTop[m])
    }
    const sum = Array.from(r.monthCount).reduce((a, b) => a + b, 0)
    expect(sum).toBe(entries.length)
    expect(r.monthKey.length).toBeGreaterThan(r.groupKey.length)
  })
})

describe('patches', () => {
  function randomOps(entries: IndexEntry[], count: number, seed: number): { ops: PatchOp[]; data: IndexEntry[] } {
    const rnd = prng(seed)
    const data = entries.slice()
    const ops: PatchOp[] = []
    for (let i = 0; i < count; i++) {
      const choice = rnd()
      if (choice < 0.4 || data.length === 0) {
        // A new photo, sometimes on a new day before, between or after the others.
        const span = data.length ? data[0].key - data[data.length - 1].key : 86_400_000_000
        const key = (data.length ? data[data.length - 1].key : keyFromIso('2024-01-01T00:00:00')) - 86_400_000_000 + Math.floor(rnd() * (span + 2 * 86_400_000_000))
        let at = data.findIndex((e) => e.key < key)
        if (at < 0) at = data.length
        const aspect = rnd() < 0.1 ? 0 : quantizeAspect(1 + Math.floor(rnd() * 3000), 1 + Math.floor(rnd() * 3000))
        data.splice(at, 0, { ...data[0], key, aspect })
        ops.push({ type: 'insert', position: at, key, aspect })
      } else if (choice < 0.7) {
        const at = Math.floor(rnd() * data.length)
        data.splice(at, 1)
        ops.push({ type: 'remove', position: at })
      } else {
        // The size arrives (same key), or the date moves by up to a day within the neighbours' range.
        const at = Math.floor(rnd() * data.length)
        const aspect = quantizeAspect(1 + Math.floor(rnd() * 3000), 1 + Math.floor(rnd() * 3000))
        const lo = at + 1 < data.length ? data[at + 1].key : data[at].key - 86_400_000_000
        const hi = at > 0 ? data[at - 1].key : data[at].key + 86_400_000_000
        const key = rnd() < 0.5 ? data[at].key : lo + Math.floor(rnd() * (hi - lo))
        data[at] = { ...data[at], key, aspect }
        ops.push({ type: 'update', position: at, key, aspect })
      }
    }
    return { ops, data }
  }

  it('one operation at a time gives the same layout as laying everything out again', () => {
    const entries = syntheticLibrary(800, 21)
    for (const mode of ['day', 'month', 'year'] as const) {
      const options = { ...DAY, mode, targetRowHeight: mode === 'year' ? 64 : 180 }
      const engine = new LayoutEngine()
      const { keys, aspects } = columns(entries)
      engine.load(keys, aspects)
      engine.setOptions(options)
      const { ops, data } = randomOps(entries, 300, mode.length)
      let result: LayoutResult | null = null
      for (const op of ops) result = engine.apply([op])
      expect(arrays(result!)).toEqual(arrays(laidOut(data, options)))
    }
  })

  it('a batch, and a bulk batch, give the same layout too', () => {
    const entries = syntheticLibrary(600, 4)
    for (const size of [20, BULK_PATCH + 1]) {
      const engine = new LayoutEngine()
      const { keys, aspects } = columns(entries)
      engine.load(keys, aspects)
      engine.setOptions(DAY)
      const { ops, data } = randomOps(entries, size, size)
      expect(arrays(engine.apply(ops)!)).toEqual(arrays(laidOut(data)))
    }
  })

  it('starts from nothing, and empties again', () => {
    const engine = new LayoutEngine()
    engine.load([], [])
    engine.setOptions(DAY)
    const key = keyFromIso('2024-05-01T10:00:00')
    let r = engine.apply([{ type: 'insert', position: 0, key, aspect: quantizeAspect(3, 2) }])!
    expect(r.count).toBe(1)
    expect(r.groupKey.length).toBe(1)
    r = engine.apply([{ type: 'remove', position: 0 }])!
    expect(r.count).toBe(0)
    expect(r.groupKey.length).toBe(0)
    expect(r.totalHeight).toBe(0)
  })

  it('refuses positions outside the index', () => {
    const engine = new LayoutEngine()
    engine.load([1], [0])
    engine.setOptions(DAY)
    expect(() => engine.apply([{ type: 'remove', position: 1 }])).toThrow(RangeError)
    expect(() => engine.apply([{ type: 'insert', position: 3, key: 0, aspect: 0 }])).toThrow(RangeError)
  })

  it('holds patches that arrive before the options', () => {
    const engine = new LayoutEngine()
    engine.load([keyFromIso('2024-05-01T10:00:00')], [quantizeAspect(3, 2)])
    expect(engine.apply([{ type: 'remove', position: 0 }])).toBeNull()
    expect(engine.setOptions(DAY).count).toBe(0)
  })
})

describe('viewport reading', () => {
  it('finds the rows and tiles in a band of the page', () => {
    const entries = syntheticLibrary(1000, 8)
    const r = laidOut(entries)
    const [first, end] = rowsIn(r, 5000, 6000)
    expect(end).toBeGreaterThan(first)
    expect(r.rowTop[first] + r.rowHeight[first]).toBeGreaterThan(5000)
    expect(r.rowTop[end - 1]).toBeLessThan(6000)
    if (first > 0) expect(r.rowTop[first - 1] + r.rowHeight[first - 1]).toBeLessThanOrEqual(5000)
    if (end < r.rowTop.length) expect(r.rowTop[end]).toBeGreaterThanOrEqual(6000)
    const [a, b] = tilesOfRows(r, first, end)
    for (let t = a; t < b; t++) {
      const rect = tileRect(r, t)
      expect(rect.y + rect.height).toBeGreaterThan(5000)
      expect(rect.y).toBeLessThan(6000)
    }
    expect(rowsIn(r, -100, 0)).toEqual([0, 0])
    expect(rowsIn(r, r.totalHeight + 10, r.totalHeight + 20)[1] - rowsIn(r, r.totalHeight + 10, r.totalHeight + 20)[0]).toBe(0)
    expect(monthAtY(r, r.totalHeight)).toBe(r.monthKey.length - 1)
  })
})

describe('worker protocol and client', () => {
  it('answers each request with its id and the layout', () => {
    const handle = createLayoutHandler()
    const { keys, aspects } = columns(sameDay([1.5, 0.75]))
    expect(handle({ id: 1, op: 'load', keys, aspects }).reply).toEqual({ id: 1, ok: true, result: null })
    const { reply, transfer } = handle({ id: 2, op: 'layout', options: DAY })
    expect(reply.ok && reply.result?.count).toBe(2)
    expect(transfer.length).toBe(18)
    const bad = handle({ id: 3, op: 'patch', ops: [{ type: 'remove', position: 9 }] })
    expect(bad.reply).toMatchObject({ id: 3, ok: false })
  })

  it('runs in-process where there is no Worker (jsdom)', async () => {
    const client = new TimelineLayoutClient()
    const { keys, aspects } = columns(syntheticLibrary(200))
    expect(await client.load(keys, aspects)).toBeNull()
    const r = await client.layout(DAY)
    expect(r?.count).toBe(200)
    const patched = await client.patch([{ type: 'remove', position: 0 }])
    expect(patched?.count).toBe(199)
    await expect(client.patch([{ type: 'remove', position: 999 }])).rejects.toThrow(/out of range/)
    client.dispose()
  })

  it('posts to the worker, and finishes in-process when the worker dies', async () => {
    class FakeWorker {
      onmessage: ((event: MessageEvent) => void) | null = null
      onerror: ((event: ErrorEvent) => void) | null = null
      handle = createLayoutHandler()
      posted = 0
      dead = false
      postMessage(request: Parameters<ReturnType<typeof createLayoutHandler>>[0]) {
        this.posted++
        if (this.dead) return
        const { reply } = this.handle(request)
        queueMicrotask(() => this.onmessage?.({ data: reply } as MessageEvent))
      }
      terminate() {}
    }
    const worker = new FakeWorker()
    const OriginalWorker = globalThis.Worker
    globalThis.Worker = FakeWorker as unknown as typeof Worker // the client only checks that Worker exists
    try {
      const client = new TimelineLayoutClient(() => worker as unknown as Worker)
      const { keys, aspects } = columns(syntheticLibrary(300))
      await client.load(keys, aspects)
      const r = await client.layout(DAY)
      expect(r?.count).toBe(300)
      expect(worker.posted).toBe(2)
      worker.dead = true
      const pending = client.patch([{ type: 'remove', position: 0 }])
      worker.onerror?.({ preventDefault() {} } as ErrorEvent)
      expect((await pending)?.count).toBe(299)
      expect((await client.patch([{ type: 'remove', position: 0 }]))?.count).toBe(298)
      expect(worker.posted).toBe(3)
    } finally {
      globalThis.Worker = OriginalWorker
    }
  })
})
