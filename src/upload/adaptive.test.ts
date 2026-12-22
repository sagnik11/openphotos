import { describe, expect, it } from 'vitest'
import { start, tick, troubled, type Control, type Range } from './adaptive'

const RANGE: Range = { min: 1, start: 4, max: 8 }
const MB = 1_000_000

/** A line and a server, as the total bytes a second that `n` uploads at once get out of them. */
type Link = {
  /** What the line carries in total, bytes a second. */
  line: number
  /** Files of this size, each with some seconds in which nothing is sent (hashing, creating, completing). */
  file?: number
  overhead?: number
  /** What one upload gets at most: long round trips limit it. */
  each?: number
  /** More at once than this and the server refuses. */
  refusesAbove?: number
  /** Time to an answer with `n` at once. */
  answer?: (n: number) => number
}

function speed(link: Link, n: number): number {
  const { line, file = 6 * MB, overhead = 0.5, each = Infinity } = link
  // Each upload gets its share of the line while it sends; the pauses let the others have more.
  let rate = Math.min(line, n * Math.min(each, line))
  for (let i = 0; i < 50; i++) {
    const share = Math.min(each, Math.max(line / n, rate / n))
    rate = Math.min(line, (n * file) / (overhead + file / share))
  }
  return rate
}

/** The same noise in every run. */
function noise(seed: number) {
  let x = seed
  return () => {
    x = (x * 1_103_515_245 + 12_345) % 2_147_483_648
    return x / 2_147_483_648
  }
}

function run(at: (second: number) => Link, seconds: number, { range = RANGE, jitter = 0.08, from = start(range) } = {}) {
  const random = noise(7)
  let c: Control = from
  const limits: number[] = []
  let sent = 0
  for (let s = 0; s < seconds; s++) {
    const link = at(s)
    const bytes = speed(link, c.limit) * (1 + (random() * 2 - 1) * jitter * 2)
    sent += bytes
    c = tick(c, { ms: 1000, bytes, busy: true, answersMs: [link.answer?.(c.limit) ?? 300] }, range)
    if (link.refusesAbove !== undefined && c.limit > link.refusesAbove) c = troubled(c, range)
    limits.push(c.limit)
  }
  const changes = (list: number[]) => list.filter((n, i) => i > 0 && n !== list[i - 1]).length
  return { limits, control: c, sent, changes: (from = 0) => changes(limits.slice(from)) }
}

const average = (list: number[]) => list.reduce((a, b) => a + b, 0) / list.length

describe('on simulated links', () => {
  it('goes up to the most on a fast link where each upload is slow by itself', () => {
    const { limits } = run(() => ({ line: 100 * MB, each: 2 * MB }), 240)
    expect(limits[0]).toBe(4)
    expect(limits.slice(0, 45)).toContain(8) // soon
    expect(average(limits.slice(60))).toBeGreaterThan(7.5)
  })

  it('goes down to two on a slow link, where more only makes every file take longer', () => {
    const { limits, sent } = run(() => ({ line: 0.25 * MB }), 600)
    expect(Math.max(...limits)).toBeLessThanOrEqual(6)
    expect(average(limits.slice(200))).toBeLessThan(3)
    expect(Math.min(...limits)).toBe(2)
    expect(sent).toBeGreaterThan(0.9 * 0.25 * MB * 600) // and loses nothing by it
  })

  it('stops where the line is full', () => {
    // Four at once fill it.
    const { limits, sent } = run(() => ({ line: 8 * MB, each: 2 * MB, overhead: 0 }), 900)
    expect(average(limits.slice(120))).toBeGreaterThan(3)
    expect(average(limits.slice(120))).toBeLessThan(5)
    expect(sent).toBeGreaterThan(0.93 * 8 * MB * 900)
  })

  it('makes up for long round trips with more at once', () => {
    const near = run(() => ({ line: 6 * MB, overhead: 0.2 }), 400)
    const far = run(() => ({ line: 6 * MB, overhead: 4 }), 400)
    expect(average(far.limits.slice(200))).toBeGreaterThan(average(near.limits.slice(200)) + 1.5)
  })

  it('follows a sudden drop and a recovery', () => {
    const fast: Link = { line: 60 * MB, each: 3 * MB }
    const slow: Link = { line: 0.5 * MB }
    const { limits } = run((s) => (s < 200 || s >= 500 ? fast : slow), 800)
    expect(average(limits.slice(100, 200))).toBeGreaterThan(7)
    expect(average(limits.slice(400, 500))).toBeLessThan(4)
    expect(average(limits.slice(600))).toBeGreaterThan(7)
  })

  it('takes one away when answers take much longer', () => {
    // Everything beyond four waits in a queue, although the total still seems to grow.
    const answer = (n: number) => (n > 4 ? 6000 : 300)
    const { limits } = run(() => ({ line: 100 * MB, each: 2 * MB, answer }), 400)
    expect(average(limits.slice(100))).toBeLessThan(5)
  })

  it('stays below what the server refuses, and tries again ever more rarely', () => {
    const { limits } = run(() => ({ line: 100 * MB, each: 2 * MB, refusesAbove: 5 }), 900)
    const refused = limits.filter((n, i) => i > 0 && n < limits[i - 1]).length
    expect(refused).toBeLessThan(12)
    expect(average(limits.slice(100))).toBeGreaterThan(2.5)
    expect(Math.max(...limits)).toBeLessThanOrEqual(5)
  })

  it('does not swing once it has settled', () => {
    for (const link of [{ line: 0.25 * MB }, { line: 8 * MB, each: 2 * MB }, { line: 3 * MB, overhead: 2 }, { line: 100 * MB, each: 2 * MB }]) {
      const result = run(() => link, 1200)
      // A short try now and then is all: at most one there and back in a minute.
      expect(result.changes(300), JSON.stringify(link)).toBeLessThanOrEqual(30)
    }
  })
})

describe('what is not a measurement', () => {
  it('changes nothing while there are not enough files to use the limit up', () => {
    let c = start(RANGE)
    for (let s = 0; s < 120; s++) c = tick(c, { ms: 1000, bytes: MB, busy: false }, RANGE)
    expect(c.limit).toBe(4)
  })

  it('keeps what it found for the files that come later', () => {
    const { control } = run(() => ({ line: 100 * MB, each: 2 * MB }), 100)
    expect(control.limit).toBe(8)
    let c = control
    for (let s = 0; s < 600; s++) c = tick(c, { ms: 1000, bytes: 0, busy: false }, RANGE)
    expect(c.limit).toBe(8)
  })

  it('ignores a gap, as after the computer slept', () => {
    let c = start(RANGE)
    for (let s = 0; s < 8; s++) c = tick(c, { ms: 1000, bytes: 4 * MB, busy: true }, RANGE)
    c = tick(c, { ms: 3_600_000, bytes: 0, busy: true }, RANGE)
    expect(c).toMatchObject({ limit: 4, seen: 0, sent: 0, rate: null })
  })
})

describe('trouble', () => {
  it('takes away almost half, once for failures close together, and never less than one', () => {
    let c: Control = { ...start(RANGE), limit: 8 }
    c = troubled(c, RANGE)
    expect(c.limit).toBe(5)
    expect(troubled(c, RANGE)).toBe(c) // the other requests of the same moment
    const seen = [c.limit]
    for (let i = 0; i < 5; i++) {
      for (let s = 0; s < 6; s++) c = tick(c, { ms: 1000, bytes: 0, busy: true }, RANGE)
      c = troubled(c, RANGE)
      seen.push(c.limit)
    }
    expect(seen).toEqual([5, 3, 2, 1, 1, 1])
  })

  it('goes back below a number that was only being tried', () => {
    const c = troubled({ ...start(RANGE), limit: 6, from: 4 }, RANGE)
    expect(c).toMatchObject({ limit: 4, from: null })
  })

  it('climbs again from one when the trouble is over', () => {
    const { limits } = run(() => ({ line: 100 * MB, each: 2 * MB }), 300, { from: { ...start(RANGE), limit: 1, wait: 30_000 } })
    expect(limits[limits.length - 1]).toBe(8)
  })
})

it('stays inside its range', () => {
  const narrow: Range = { min: 1, start: 4, max: 2 }
  expect(start(narrow).limit).toBe(2)
  const { limits } = run(() => ({ line: 100 * MB, each: MB }), 200, { range: narrow, from: start(narrow) })
  expect(Math.max(...limits)).toBe(2)
})
