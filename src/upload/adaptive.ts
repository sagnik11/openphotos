/**
 * How many uploads run at once, decided by what the connection does. Pure: `tick` gets what happened in the last
 * moment (bytes sent, waiting times, whether the limit was used up) and returns the next state; the engine keeps
 * the state and obeys `limit`.
 *
 * It looks for the smallest number that sends about as much as the line can carry:
 *
 *  - It measures the bytes a second of all uploads together, over a window of several seconds.
 *  - From time to time it tries more at once. It stays there only if the total really grew; otherwise it goes back,
 *    then tries fewer, and stays there if nothing was lost.
 *  - A try that changed nothing makes it wait longer before the next one (up to two minutes), so it settles instead
 *    of swinging.
 *  - Answers that take much longer than they used to (the line's buffers or the server are full) take one away.
 *  - A failure that says "too much" (`troubled`: 429, 503, a timeout, a lost connection) takes away almost half at
 *    once, and the next try upwards waits.
 *  - When the total changes a lot by itself (another network), it starts looking again.
 */

export type Range = {
  /** The least that ever runs at once. */
  min: number
  start: number
  max: number
}

export type Tick = {
  /** Time since the last tick. */
  ms: number
  /** Bytes that left the browser in that time, over all uploads. */
  bytes: number
  /** Whether there was enough to do to use the limit up. Otherwise the speed says nothing about the limit. */
  busy: boolean
  /** From the last byte of a request to its answer, for requests that ended in that time. */
  answersMs?: number[]
}

export type Control = {
  /** How many may run at once now. */
  limit: number
  /** While another number than this one is tried: the one to go back to. */
  from: number | null
  /** Which way the next try goes. */
  direction: 1 | -1
  /** Bytes a second at the settled limit; null until measured. */
  rate: number | null
  /** The usual time to an answer; null until measured. */
  answer: number | null
  /** Time left in which nothing is measured: requests from before the change are still ending. */
  settle: number
  /** Time left until the next try, and how long to wait after one that changed nothing. */
  wait: number
  pause: number
  /** Time left in which more trouble is taken for the same trouble. */
  grace: number
  /** The window so far. */
  seen: number
  sent: number
  answers: number[]
}

export const WINDOW_MS = 6000
export const SETTLE_MS = 3000
/** A longer gap between ticks (a sleeping computer, a tab in the background) breaks the window. */
const GAP_MS = 4000
const FIRST_PAUSE_MS = 15_000
const MAX_PAUSE_MS = 120_000
const TROUBLE_PAUSE_MS = 30_000
const GRACE_MS = 5000
/** Trying fewer stops at 2: one at a time leaves the line idle between files. Trouble goes below it. */
const QUIET_MIN = 2
/** The share of the gain that perfect scaling would give which counts as "it really grew". */
const WORTH = 0.4
/** Fewer at once are as good when they send at least this share of what was sent before. */
const AS_GOOD = 0.93

const clamp = (n: number, range: Range) => Math.max(range.min, Math.min(range.max, n))
const median = (values: number[]) => [...values].sort((a, b) => a - b)[Math.floor(values.length / 2)]
const emptyWindow = () => ({ seen: 0, sent: 0, answers: [] as number[] })

export function start(range: Range): Control {
  return {
    limit: clamp(range.start, range),
    from: null,
    direction: 1,
    rate: null,
    answer: null,
    settle: SETTLE_MS,
    wait: 0,
    pause: FIRST_PAUSE_MS,
    grace: 0,
    ...emptyWindow(),
  }
}

/** Runs `limit` from now on, and measures once the requests from before have mostly ended. */
function moveTo(c: Control, limit: number, change: Partial<Control> = {}): Control {
  return { ...c, ...emptyWindow(), limit, settle: SETTLE_MS, ...change }
}

/** A request failed in a way that asks for less. Failures close together count once. */
export function troubled(c: Control, range: Range): Control {
  if (c.grace > 0) return c
  const limit = clamp(Math.min(c.limit - 1, c.from ?? c.limit, Math.ceil(c.limit * 0.6)), range)
  const pause = Math.min(MAX_PAUSE_MS, Math.max(TROUBLE_PAUSE_MS, c.pause * 2))
  return moveTo(c, limit, { from: null, direction: 1, rate: null, pause, wait: pause, grace: GRACE_MS })
}

export function tick(before: Control, t: Tick, range: Range): Control {
  const c = { ...before, grace: Math.max(0, before.grace - t.ms) }
  // The computer slept, or there were not enough files to use the limit up: this window says nothing.
  if (t.ms > GAP_MS || !t.busy) return { ...c, ...emptyWindow() }
  if (c.settle > 0) return { ...c, settle: Math.max(0, c.settle - t.ms) }
  c.wait = Math.max(0, c.wait - t.ms)
  c.seen += t.ms
  c.sent += t.bytes
  c.answers = [...c.answers, ...(t.answersMs ?? [])]
  if (c.seen < WINDOW_MS) return c

  const rate = (c.sent / c.seen) * 1000
  const answer = c.answers.length > 0 ? median(c.answers) : null
  const slow = answer !== null && c.answer !== null && answer > c.answer * 3 + 1000
  // The usual time is the best one seen, slowly forgotten.
  if (answer !== null) c.answer = c.answer === null ? answer : Math.min(answer, c.answer * 1.02)
  Object.assign(c, emptyWindow())
  return c.from === null ? settled(c, rate, slow, range) : tried(c, c.from, rate, slow, range)
}

/** The window of a try is over: stay, or go back. */
function tried(c: Control, from: number, rate: number, slow: boolean, range: Range): Control {
  const was = c.rate ?? 0
  if (c.limit > from) {
    const grew = rate >= was * (1 + (WORTH * (c.limit - from)) / from)
    if (grew && !slow) return { ...c, from: null, rate, pause: FIRST_PAUSE_MS, wait: 0 } // more may be better still
    if (from > Math.max(range.min, QUIET_MIN)) return moveTo(c, clamp(from, range), { from: null, direction: -1, wait: c.pause })
  } else if (rate >= was * AS_GOOD) {
    // `rate` stays what it was, so that several small losses do not add up unnoticed.
    return { ...c, from: null, wait: c.pause }
  }
  // Neither more nor fewer is better: stay, and leave it alone for longer.
  const pause = Math.min(MAX_PAUSE_MS, c.pause * 2)
  return moveTo(c, clamp(from, range), { from: null, direction: 1, pause, wait: pause })
}

function settled(c: Control, rate: number, slow: boolean, range: Range): Control {
  if (slow && c.limit > QUIET_MIN) {
    const pause = Math.min(MAX_PAUSE_MS, c.pause * 2)
    return moveTo(c, clamp(c.limit - 1, range), { rate: null, direction: 1, pause, wait: pause })
  }
  if (c.rate !== null && (rate < c.rate * 0.6 || rate > c.rate * 1.6)) {
    return { ...c, rate, direction: rate > c.rate ? 1 : -1, pause: FIRST_PAUSE_MS, wait: 0 }
  }
  const now = { ...c, rate: c.rate === null ? rate : c.rate * 0.7 + rate * 0.3 }
  if (now.wait > 0) return now

  const more = now.limit < range.max
  const fewer = now.limit > Math.max(range.min, QUIET_MIN)
  // One more is hard to tell from noise when many run, so tries go up by two.
  if (more && (now.direction === 1 || !fewer)) {
    return moveTo(now, clamp(now.limit + (now.limit < 3 ? 1 : 2), range), { from: now.limit })
  }
  if (!fewer) return now
  // At the top because the total kept growing: looking down can wait.
  if (now.direction === 1) return { ...now, direction: -1, wait: now.pause }
  return moveTo(now, now.limit - 1, { from: now.limit })
}
