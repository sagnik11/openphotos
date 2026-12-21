import { describe, expect, it, vi } from 'vitest'
import { ThumbQueue } from './thumbQueue'

function setup(maxInFlight = 2) {
  let now = 0
  const timers: Array<{ fn: () => void; at: number; id: number }> = []
  let nextId = 0
  const queue = new ThumbQueue({
    maxInFlight,
    now: () => now,
    setTimer: (fn, ms) => {
      const id = ++nextId
      timers.push({ fn, at: now + ms, id })
      return id
    },
    clearTimer: (id) => {
      const at = timers.findIndex((t) => t.id === id)
      if (at >= 0) timers.splice(at, 1)
    },
    afterFrame: (fn) => fn(),
  })
  const started: string[] = []
  const want = (id: string, top: number, left = 0) => queue.want(id, { top, left }, () => started.push(id))
  const advance = (ms: number) => {
    now += ms
    for (const t of [...timers].sort((a, b) => a.at - b.at)) {
      if (t.at <= now) {
        timers.splice(timers.indexOf(t), 1)
        t.fn()
      }
    }
  }
  return { queue, started, want, advance }
}

describe('ThumbQueue', () => {
  it('starts tiles top to bottom, then left to right', () => {
    const { queue, started, want } = setup(1)
    want('busy', 0)
    want('c', 500, 0)
    want('b', 200, 300)
    want('a', 200, 0)
    expect(started).toEqual(['busy'])
    queue.done('busy')
    queue.done('a')
    queue.done('b')
    expect(started).toEqual(['busy', 'a', 'b', 'c'])
  })

  it('never has more than the cap in flight', () => {
    const { queue, started, want } = setup(3)
    for (let i = 0; i < 10; i++) want(`t${i}`, i * 100)
    expect(started).toEqual(['t0', 't1', 't2'])
    expect(queue.stats()).toMatchObject({ inFlight: 3, pending: 7 })
    queue.done('t1')
    expect(started).toEqual(['t0', 't1', 't2', 't3'])
    expect(queue.stats().inFlight).toBe(3)
  })

  it('defaults to six at once', () => {
    const queue = new ThumbQueue()
    const started = vi.fn()
    for (let i = 0; i < 20; i++) queue.want(`t${i}`, { top: i, left: 0 }, started)
    expect(started).toHaveBeenCalledTimes(6)
    queue.dispose()
  })

  it('drops a tile that left the margin, pending or in flight, and frees its slot', () => {
    const { queue, started, want } = setup(1)
    want('a', 0)
    want('b', 100)
    want('c', 200)
    queue.cancel('b') // pending: never starts
    queue.cancel('a') // in flight: the slot goes to the next
    expect(started).toEqual(['a', 'c'])
    expect(queue.stats()).toMatchObject({ inFlight: 1, pending: 0 })
  })

  it('drops a tile that is no longer near when its turn comes (a late "left the margin")', () => {
    const { queue, started, want } = setup(1)
    want('a', 0)
    const near = { b: false, c: true }
    queue.want('b', { top: 100, left: 0 }, () => started.push('b'), () => near.b)
    queue.want('c', { top: 200, left: 0 }, () => started.push('c'), () => near.c)
    queue.done('a')
    expect(started).toEqual(['a', 'c'])
    expect(queue.stats()).toMatchObject({ pending: 0, inFlight: 1 })
  })

  it('pauses while scrolling fast and resumes 120 ms after it slows', () => {
    const { queue, started, want, advance } = setup(2)
    queue.scrolled(0, 1000)
    advance(16)
    queue.scrolled(800, 1000) // 50 screens a second
    expect(queue.isPaused).toBe(true)
    want('a', 900)
    want('b', 1000)
    expect(started).toEqual([])
    advance(100)
    queue.scrolled(1600, 1000) // still fast: the pause is extended
    advance(100)
    expect(started).toEqual([])
    // Tiles scrolled past leave the margin before the pause ends, so they never start.
    queue.cancel('a')
    advance(20)
    expect(queue.isPaused).toBe(false)
    expect(started).toEqual(['b'])
  })

  it('pauses for fast wheeling even where the page cannot scroll (waiting at the end for a page)', () => {
    const { queue, started, want, advance } = setup(2)
    queue.wheeled(100, 1000)
    advance(1000)
    queue.wheeled(100, 1000) // a lone notch after a pause: slow
    expect(queue.isPaused).toBe(false)
    advance(16)
    queue.wheeled(400, 1000) // 25 screens a second
    expect(queue.isPaused).toBe(true)
    want('a', 0)
    expect(started).toEqual([])
    advance(120)
    expect(started).toEqual(['a'])
  })

  it('does not pause for slow scrolling', () => {
    const { queue, started, want, advance } = setup(2)
    queue.scrolled(0, 1000)
    advance(1000)
    queue.scrolled(1500, 1000) // 1.5 screens a second
    expect(queue.isPaused).toBe(false)
    want('a', 0)
    expect(started).toEqual(['a'])
  })

  it('starts an image it loaded before at once, without a slot (the browser cache has it)', () => {
    const { queue, started, want } = setup(1)
    want('a', 0)
    queue.done('a')
    want('b', 100)
    want('a', 0)
    expect(started).toEqual(['a', 'b', 'a'])
    expect(queue.stats().inFlight).toBe(1)
  })

  it('tries a failed image again next time', () => {
    const { queue, started, want } = setup(1)
    want('a', 0)
    queue.done('a', false)
    want('b', 100)
    queue.done('b')
    want('a', 0)
    expect(started).toEqual(['a', 'b', 'a'])
    expect(queue.stats().inFlight).toBe(1)
  })
})
