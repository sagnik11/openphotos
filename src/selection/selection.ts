/**
 * Selection and keyboard movement in the photo grid (OP-040), as pure functions so they can be tested without a
 * DOM. The selection is a set of photo ids, never DOM nodes: the server grid only keeps the rows near the viewport
 * in the page, so a selected tile may not exist in the DOM at all.
 */

/** The ids from `from` to `to` (both included) in list order; just `to` when `from` is not in the list. */
export function rangeIds(order: readonly string[], from: string | null, to: string): string[] {
  const end = order.indexOf(to)
  if (end < 0) return []
  const start = from === null ? -1 : order.indexOf(from)
  if (start < 0) return [to]
  return start <= end ? order.slice(start, end + 1) : order.slice(end, start + 1)
}

/** How a tile was clicked: Shift extends a range, Ctrl or Cmd toggles (as in a file manager). */
export type ClickKind = 'plain' | 'range' | 'toggle'

export const clickKind = (e: { shiftKey: boolean; ctrlKey: boolean; metaKey: boolean }): ClickKind =>
  e.shiftKey ? 'range' : e.ctrlKey || e.metaKey ? 'toggle' : 'plain'

export type GridKey = 'ArrowLeft' | 'ArrowRight' | 'ArrowUp' | 'ArrowDown' | 'Home' | 'End' | 'PageUp' | 'PageDown'

export const GRID_KEYS: ReadonlySet<string> = new Set<GridKey>([
  'ArrowLeft',
  'ArrowRight',
  'ArrowUp',
  'ArrowDown',
  'Home',
  'End',
  'PageUp',
  'PageDown',
])

export type GridShape = {
  /** Tiles in the list (loaded so far). */
  count: number
  /** Tiles per row. */
  columns: number
  /** Rows that fit in one screen, for PageUp and PageDown. */
  pageRows: number
}

/**
 * Where focus goes from tile `index` for a key, in a grid of equal rows (the server grid). Arrows move by one tile
 * (left and right do not wrap to the next row; up and down keep the column, and down onto a shorter last row lands
 * on its last tile), Home and End go to the ends of the row (with Ctrl or Cmd, of the list), PageUp and PageDown by
 * a screen of rows. Returns the same index at an edge.
 */
export function moveInRows(key: GridKey, index: number, shape: GridShape, toEnds = false): number {
  const { count, pageRows } = shape
  const columns = Math.max(1, shape.columns)
  if (count <= 0) return 0
  const last = count - 1
  const column = index % columns
  const rowStart = index - column
  switch (key) {
    case 'ArrowLeft':
      return column > 0 ? index - 1 : index
    case 'ArrowRight':
      return column < columns - 1 && index < last ? index + 1 : index
    case 'ArrowUp':
      return index - columns >= 0 ? index - columns : index
    case 'ArrowDown':
      // The next row exists if its first tile does; land on the same column or the row's last tile.
      return rowStart + columns <= last ? Math.min(index + columns, last) : index
    case 'Home':
      return toEnds ? 0 : rowStart
    case 'End':
      return toEnds ? last : Math.min(rowStart + columns - 1, last)
    case 'PageUp': {
      const rows = Math.max(1, pageRows)
      return Math.max(column, index - rows * columns)
    }
    case 'PageDown': {
      const rows = Math.max(1, pageRows)
      const target = index + rows * columns
      if (target <= last) return target
      // Past the end: the same column in the last row, or the last tile when that row is shorter.
      const lastRowStart = last - (last % columns)
      return Math.max(index, Math.min(lastRowStart + column, last))
    }
  }
}

export type Box = { left: number; top: number; right: number; bottom: number }

/**
 * Where focus goes in a grid whose tiles do not sit in rows (the browser-only library's masonry columns): the
 * nearest tile in the arrow's direction, judged by the tiles' boxes. Home and End go to the first and last tile,
 * PageUp and PageDown to the tile nearest one screen (`page` pixels) up or down. Returns `index` when nothing is
 * in that direction.
 */
export function moveByBoxes(key: GridKey, index: number, boxes: readonly Box[], page: number): number {
  const from = boxes[index]
  if (!from) return index
  if (key === 'Home') return 0
  if (key === 'End') return boxes.length - 1
  const cx = (from.left + from.right) / 2
  const cy = (from.top + from.bottom) / 2
  let best = index
  let bestScore = Number.POSITIVE_INFINITY
  boxes.forEach((box, i) => {
    if (i === index) return
    const bx = (box.left + box.right) / 2
    const by = (box.top + box.bottom) / 2
    let score: number
    switch (key) {
      case 'ArrowRight':
        if (box.left < from.right - 1) return
        score = box.left - from.right + Math.abs(by - cy) * 2
        break
      case 'ArrowLeft':
        if (box.right > from.left + 1) return
        score = from.left - box.right + Math.abs(by - cy) * 2
        break
      case 'ArrowDown':
        if (box.top < from.bottom - 1) return
        score = box.top - from.bottom + Math.abs(bx - cx) * 2
        break
      case 'ArrowUp':
        if (box.bottom > from.top + 1) return
        score = from.top - box.bottom + Math.abs(bx - cx) * 2
        break
      case 'PageDown':
        if (by <= cy) return
        score = Math.abs(by - (cy + page)) + Math.abs(bx - cx) * 2
        break
      case 'PageUp':
        if (by >= cy) return
        score = Math.abs(by - (cy - page)) + Math.abs(bx - cx) * 2
        break
      default:
        return
    }
    if (score < bestScore) {
      bestScore = score
      best = i
    }
  })
  return best
}

/** True when a key event comes from a place that types text (shortcuts must not fire there). */
export function isTextEntry(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false
  if (target.isContentEditable) return true
  if (target instanceof HTMLTextAreaElement || target instanceof HTMLSelectElement) return true
  if (target instanceof HTMLInputElement) {
    return !['checkbox', 'radio', 'button', 'submit', 'reset', 'file', 'range', 'color'].includes(target.type)
  }
  return false
}
