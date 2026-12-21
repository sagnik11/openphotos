/**
 * Fixtures for the timeline tests and the layout benchmark: synthetic libraries and a layout checker. Not imported
 * by the app.
 */
import { FLAG_VIDEO, keyFromIso, quantizeAspect, type IndexEntry } from '../timeline/format'
import type { LayoutResult } from '../timeline/layout'

/** A deterministic PRNG (mulberry32). */
export function prng(seed: number): () => number {
  let a = seed >>> 0
  return () => {
    a = (a + 0x6d2b79f5) >>> 0
    let t = a
    t = Math.imul(t ^ (t >>> 15), t | 1)
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61)
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}

export function uuidFrom(n: number): string {
  const hex = n.toString(16).padStart(32, '0')
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`
}

const SHAPES: [number, number][] = [
  [6000, 4000], [6000, 4000], [6000, 4000], [6000, 4000], [6000, 4000], [6000, 4000],
  [4000, 6000], [4000, 6000], [4000, 6000], [4032, 3024], [1170, 2532], [12000, 2000], [1080, 1080],
]

/**
 * A library shaped like the owner's: sessions and bursts over many years, mostly 3:2 DSLR frames in both
 * orientations, phone shots, panoramas, screenshots, 5 % videos. Newest first, as the index is.
 */
export function syntheticLibrary(count: number, seed = 34): IndexEntry[] {
  const rnd = prng(seed)
  const out: IndexEntry[] = []
  let key = keyFromIso('2026-12-01T12:00:00')
  const steps = [1, 1, 200_000, 2_000_000, 60_000_000, 3_600_000_000, 86_400_000_000]
  for (let i = 0; i < count; i++) {
    key -= steps[Math.floor(rnd() * steps.length)]
    const [w, h] = SHAPES[Math.floor(rnd() * SHAPES.length)]
    const video = rnd() < 0.05
    out.push({
      id: uuidFrom(count - i),
      key,
      aspect: rnd() < 0.01 ? 0 : quantizeAspect(w, h),
      color: Math.floor(rnd() * 65535) + 1,
      flags: video ? FLAG_VIDEO : 0,
      durationMs: video ? 30_000 : 0,
    })
  }
  return out
}

export function columns(entries: readonly IndexEntry[]): { keys: Float64Array; aspects: Uint16Array } {
  return { keys: Float64Array.from(entries, (e) => e.key), aspects: Uint16Array.from(entries, (e) => e.aspect) }
}

/**
 * Checks the structural rules of a layout and returns a list of problems (empty when it is right): every tile is in
 * exactly one row, rows are in order inside their group, groups tile the page, and a row either fills the width
 * (within 1 px) or is the last of its group or was capped at the maximum height.
 */
export function layoutProblems(r: LayoutResult, count: number, maxRowHeight: number): string[] {
  const problems: string[] = []
  const W = r.options.width
  const g = r.options.gap
  if (r.count !== count) problems.push(`count ${r.count} != ${count}`)
  const seen = new Uint8Array(count)
  let expectedFirst = 0
  for (let row = 0; row < r.rowTop.length; row++) {
    const first = r.rowFirst[row]
    const n = r.rowCount[row]
    if (first !== expectedFirst) problems.push(`row ${row} starts at ${first}, expected ${expectedFirst}`)
    if (n === 0) problems.push(`row ${row} is empty`)
    expectedFirst = first + n
    for (let t = first; t < first + n; t++) {
      if (seen[t]) problems.push(`tile ${t} in two rows`)
      seen[t] = 1
      if (r.tileRow[t] !== row) problems.push(`tile ${t} says row ${r.tileRow[t]}, is in ${row}`)
      if (t > first && r.tileX[t] < r.tileX[t - 1] + r.tileWidth[t - 1] + g - 1) problems.push(`tiles ${t - 1}/${t} overlap`)
      if (r.tileWidth[t] < 1) problems.push(`tile ${t} has width ${r.tileWidth[t]}`)
    }
    if (r.tileX[first] !== 0) problems.push(`row ${row} does not start at 0`)
    const right = r.tileX[first + n - 1] + r.tileWidth[first + n - 1]
    if (right > W + 1) problems.push(`row ${row} overflows: ${right} > ${W}`)
    const group = r.rowGroup[row]
    const lastOfGroup = row === r.groupFirstRow[group] + r.groupRowCount[group] - 1
    const capped = Math.abs(r.rowHeight[row] - Math.round(maxRowHeight)) <= 1
    if (right < W - 1 && !lastOfGroup && !capped) problems.push(`row ${row} does not fill: ${right} < ${W}`)
    if (row > 0 && r.rowTop[row] <= r.rowTop[row - 1]) problems.push(`row ${row} is not below row ${row - 1}`)
  }
  if (expectedFirst !== count) problems.push(`rows cover ${expectedFirst} of ${count} tiles`)
  let top = 0
  let start = 0
  for (let group = 0; group < r.groupTop.length; group++) {
    if (r.groupTop[group] !== top) problems.push(`group ${group} top ${r.groupTop[group]} != ${top}`)
    if (r.groupStart[group] !== start) problems.push(`group ${group} start ${r.groupStart[group]} != ${start}`)
    const firstRow = r.groupFirstRow[group]
    const rows = r.groupRowCount[group]
    if (r.rowFirst[firstRow] !== start) problems.push(`group ${group} first row starts at ${r.rowFirst[firstRow]}`)
    let items = 0
    for (let row = firstRow; row < firstRow + rows; row++) {
      items += r.rowCount[row]
      if (r.rowGroup[row] !== group) problems.push(`row ${row} is not in group ${group}`)
    }
    if (items !== r.groupCount[group]) problems.push(`group ${group} rows hold ${items}, count ${r.groupCount[group]}`)
    if (r.rowTop[firstRow] < top + r.options.headerHeight) problems.push(`group ${group} rows overlap its header`)
    top += r.groupHeight[group]
    start += r.groupCount[group]
  }
  if (Math.abs(top - r.totalHeight) > 1e-6) problems.push(`total height ${r.totalHeight} != ${top}`)
  return problems
}
