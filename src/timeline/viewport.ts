/**
 * Reading a `LayoutResult` on the main thread: which rows are in a band of the page, where a tile is, which group
 * or month a scroll position is in. Binary searches over the typed arrays; no layout work.
 */
import type { LayoutResult } from './layout'

export type Rect = { x: number; y: number; width: number; height: number }

/** Index of the last element of `sorted` (ascending) that is <= `value`, or -1. */
function lastAtOrBefore(sorted: Float64Array, value: number): number {
  let lo = 0
  let hi = sorted.length - 1
  if (hi < 0 || sorted[0] > value) return -1
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1
    if (sorted[mid] <= value) lo = mid
    else hi = mid - 1
  }
  return lo
}

/** The rows that overlap [top, bottom) as [first, end), end exclusive; [0, 0) when none. */
export function rowsIn(layout: LayoutResult, top: number, bottom: number): [number, number] {
  const rows = layout.rowTop.length
  if (!rows || bottom <= top) return [0, 0]
  let first = Math.max(0, lastAtOrBefore(layout.rowTop, top))
  if (layout.rowTop[first] + layout.rowHeight[first] <= top) first++
  let end = lastAtOrBefore(layout.rowTop, bottom - 1e-9) + 1
  end = Math.max(first, Math.min(rows, end))
  return [first, end]
}

/** The tiles (item positions) of rows [first, end) as [firstTile, endTile). */
export function tilesOfRows(layout: LayoutResult, first: number, end: number): [number, number] {
  if (end <= first) return [0, 0]
  const last = end - 1
  return [layout.rowFirst[first], layout.rowFirst[last] + layout.rowCount[last]]
}

export function tileRect(layout: LayoutResult, item: number): Rect {
  const row = layout.tileRow[item]
  return { x: layout.tileX[item], y: layout.rowTop[row], width: layout.tileWidth[item], height: layout.rowHeight[row] }
}

/** The group whose span contains `y` (the last group starting at or before it). */
export function groupAtY(layout: LayoutResult, y: number): number {
  return Math.max(0, lastAtOrBefore(layout.groupTop, y))
}

/** The group holding an item. */
export function groupOfItem(layout: LayoutResult, item: number): number {
  return layout.rowGroup[layout.tileRow[item]]
}

/** The month entry (scrubber) whose span contains `y`. */
export function monthAtY(layout: LayoutResult, y: number): number {
  return Math.max(0, lastAtOrBefore(layout.monthTop, y))
}
