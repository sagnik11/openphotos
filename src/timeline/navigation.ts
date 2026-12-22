/**
 * Keyboard movement in the justified timeline (04-browse-sort-filter.md section 9), as a pure function of the layout:
 * rows have different numbers of tiles, so up and down go to the tile of the next row whose centre is nearest.
 */
import { moveByBoxes, type GridKey } from '../selection/selection'
import type { LayoutResult } from './layout'
import { rowsIn } from './viewport'

export type MoveOptions = {
  /** Ctrl or Cmd: Home and End go to the first and last item. */
  toEnds?: boolean
  /** Alt: up and down go to the previous and next group. */
  byGroup?: boolean
  /** The viewport's height, for PageUp and PageDown. */
  pageHeight?: number
}

/** The tile of `row` whose centre is nearest to `x`. */
function nearestInRow(layout: LayoutResult, row: number, x: number): number {
  const first = layout.rowFirst[row]
  const end = first + layout.rowCount[row]
  let best = first
  let bestDistance = Number.POSITIVE_INFINITY
  for (let t = first; t < end; t++) {
    const d = Math.abs(layout.tileX[t] + layout.tileWidth[t] / 2 - x)
    if (d < bestDistance) {
      bestDistance = d
      best = t
    }
  }
  return best
}

/**
 * Where focus goes from item `index` for a key. Left and right step through the items in reading order (across
 * rows); up and down keep the nearest horizontal position; Home and End go to the ends of the row (with Ctrl or Cmd,
 * of the timeline); PageUp and PageDown move by a viewport; Alt with up or down goes to the first item of the current,
 * previous or next group. Returns `index` at an edge.
 */
export function moveInLayout(layout: LayoutResult, index: number, key: GridKey, options: MoveOptions = {}): number {
  const count = layout.count
  if (count === 0 || index < 0 || index >= count) return 0
  const row = layout.tileRow[index]
  const centre = layout.tileX[index] + layout.tileWidth[index] / 2
  const rows = layout.rowTop.length
  if (options.byGroup && (key === 'ArrowUp' || key === 'ArrowDown')) {
    const group = layout.rowGroup[row]
    const start = layout.groupStart[group]
    if (key === 'ArrowUp') return index > start ? start : group > 0 ? layout.groupStart[group - 1] : index
    return group + 1 < layout.groupStart.length ? layout.groupStart[group + 1] : index
  }
  // Bento tiles span rows, so up and down are judged by the tiles' boxes, among those near in reading order.
  if (layout.options.style === 'bento' && (key === 'ArrowUp' || key === 'ArrowDown')) {
    const from = Math.max(0, index - 40)
    const to = Math.min(count, index + 41)
    const boxes = Array.from({ length: to - from }, (_, i) => {
      const t = from + i
      const left = layout.tileX[t]
      const top = layout.rowTop[layout.tileRow[t]]
      return { left, top, right: left + layout.tileWidth[t], bottom: top + layout.tileHeight[t] }
    })
    return from + moveByBoxes(key, index - from, boxes, 0)
  }
  switch (key) {
    case 'ArrowLeft':
      return index > 0 ? index - 1 : index
    case 'ArrowRight':
      return index < count - 1 ? index + 1 : index
    case 'ArrowUp':
      return row > 0 ? nearestInRow(layout, row - 1, centre) : index
    case 'ArrowDown':
      return row < rows - 1 ? nearestInRow(layout, row + 1, centre) : index
    case 'Home':
      return options.toEnds ? 0 : layout.rowFirst[row]
    case 'End':
      return options.toEnds ? count - 1 : layout.rowFirst[row] + layout.rowCount[row] - 1
    case 'PageUp':
    case 'PageDown': {
      const page = Math.max(1, options.pageHeight ?? 600)
      const y = layout.rowTop[row] + (key === 'PageDown' ? page : -page)
      if (key === 'PageUp' && y < 0) return row > 0 ? nearestInRow(layout, 0, centre) : index
      if (key === 'PageDown' && y >= layout.totalHeight) return row < rows - 1 ? nearestInRow(layout, rows - 1, centre) : index
      const [first, end] = rowsIn(layout, y, y + 1)
      // Between rows (a header or a gap): the next row down, or the last row above.
      let target = first < end ? first : Math.min(rows - 1, first)
      if (target === row) target = key === 'PageDown' ? Math.min(rows - 1, row + 1) : Math.max(0, row - 1)
      return nearestInRow(layout, target, centre)
    }
  }
}
