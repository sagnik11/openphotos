/**
 * The timeline layout engine (OP-034). It runs inside the layout worker (`layout.worker.ts`); the main thread only
 * reads the typed arrays it returns. The algorithm is described in docs/design/timeline.md.
 *
 * Input: the index's keys and quantised aspect ratios, in timeline order, plus a width, a target row height and a
 * grouping mode. Output (`LayoutResult`):
 *
 *  - tiles, in index order: x, width and row;
 *  - rows: top (absolute, px), height, first tile, tile count, group;
 *  - groups (day, month or year): key, first item, count, top, height, first row, row count; the header is the
 *    first `headerHeight` px of the group;
 *  - months: key, top and count, in every mode, for the scrubber.
 *
 * Day and month groups are justified rows: within a group the items keep their aspect ratio and the row breaks are
 * chosen by dynamic programming to keep every row close to the target height. Year groups are square tiles with a new
 * row for each month.
 *
 * Patches (insert, remove, update one item) lay out only the group they touch and then rebuild the flat arrays, which
 * is a copy, not a layout. More than `BULK_PATCH` operations at once lay everything out again.
 */
import { aspectOf, TRAIT_FAVORITE, TRAIT_FEATURE, TRAIT_VIDEO } from './format'
import { civilFromDays, dayOf, groupKeyFn, monthKey, monthOfGroup, type LayoutMode } from './groups'

/** How a group's items are placed: justified rows (the timeline), one row each (the list) or bento tiles. */
export type LayoutStyle = 'justified' | 'list' | 'bento'

export type LayoutOptions = {
  /** Content width in CSS px. */
  width: number
  /** Target row height in px (day, month); the square tile size in year mode. */
  targetRowHeight: number
  mode: LayoutMode
  /** `list` rows are `targetRowHeight` high; `bento` takes its cell size from the width. Default `justified`. */
  style?: LayoutStyle
  /** Space between tiles and between rows (px). */
  gap?: number
  /** Height reserved for each group's header, at the top of the group (px). */
  headerHeight?: number
  /** Space after each group (px). */
  groupGap?: number
}

export type ResolvedLayoutOptions = Required<LayoutOptions>

export const LAYOUT_DEFAULTS = { gap: 4, headerHeight: 48, groupGap: 16 } as const

/** A full row may shrink to this fraction of the target height (more, smaller tiles). */
export const MIN_ROW_RATIO = 0.6
/** ...or grow to this multiple. A row that would be taller (a few very tall pictures) stops here, left-aligned. */
export const MAX_ROW_RATIO = 1.6
/**
 * A group's last row is stretched to the width only up to this multiple of the target height; with fewer pictures it
 * keeps the target height and is left-aligned (it is not blown up to fill the width).
 */
export const LAST_ROW_STRETCH = 1.25
/** Pictures taller than 1:4 are shown cropped to 1:4. */
export const MIN_ASPECT = 0.25
/** The aspect assumed until the server knows the size. */
export const UNKNOWN_ASPECT = 1
/** No row holds more items than this (bounds the search; only reached with tiny tiles on huge screens). */
export const MAX_ROW_ITEMS = 64
/** More patch operations than this at once: lay everything out again. */
export const BULK_PATCH = 256

export type PatchOp =
  | { type: 'insert'; position: number; key: number; aspect: number; traits?: number }
  | { type: 'remove'; position: number }
  | { type: 'update'; position: number; key: number; aspect: number; traits?: number }

export type LayoutResult = {
  /** Increases with every result from one engine. */
  version: number
  options: ResolvedLayoutOptions
  count: number
  totalHeight: number
  tileX: Float32Array
  tileWidth: Float32Array
  /** The row's height, except in bento, where a tile may be two cells tall. */
  tileHeight: Float32Array
  tileRow: Uint32Array
  rowTop: Float64Array
  rowHeight: Float32Array
  rowFirst: Uint32Array
  rowCount: Uint32Array
  rowGroup: Uint32Array
  groupKey: Int32Array
  groupStart: Uint32Array
  groupCount: Uint32Array
  groupTop: Float64Array
  groupHeight: Float64Array
  groupFirstRow: Uint32Array
  groupRowCount: Uint32Array
  monthKey: Int32Array
  monthTop: Float64Array
  monthCount: Uint32Array
}

/** The buffers of a result, for `postMessage` transfer lists. */
export function transferables(r: LayoutResult): ArrayBuffer[] {
  return [
    r.tileX, r.tileWidth, r.tileHeight, r.tileRow, r.rowTop, r.rowHeight, r.rowFirst, r.rowCount, r.rowGroup, r.groupKey,
    r.groupStart, r.groupCount, r.groupTop, r.groupHeight, r.groupFirstRow, r.groupRowCount, r.monthKey, r.monthTop,
    r.monthCount,
  ].map((a) => a.buffer as ArrayBuffer)
}

type GroupLayout = {
  key: number
  count: number
  tileX: Float32Array
  tileW: Float32Array
  /** Only where tiles differ from their row's height (bento). */
  tileH?: Float32Array
  /** Row of each tile, within the group. */
  tileRow: Uint32Array
  /** Row tops relative to the group's top (the header comes first). */
  rowTop: number[]
  rowHeight: number[]
  rowFirst: number[]
  rowCount: number[]
  /** Header, rows and the gap after the group. */
  height: number
  /** Year mode: one block per month (month key, first row within the group, items). */
  months: { key: number; row: number; count: number }[] | null
}

export function resolveOptions(options: LayoutOptions): ResolvedLayoutOptions {
  const width = Number.isFinite(options.width) ? Math.max(0, options.width) : 0
  const targetRowHeight = Number.isFinite(options.targetRowHeight) ? Math.max(1, options.targetRowHeight) : 1
  const pick = (v: number | undefined, d: number) => (v !== undefined && Number.isFinite(v) ? Math.max(0, v) : d)
  return {
    width,
    targetRowHeight,
    mode: options.mode === 'month' || options.mode === 'year' || options.mode === 'flat' ? options.mode : 'day',
    style: options.style === 'list' || options.style === 'bento' ? options.style : 'justified',
    gap: pick(options.gap, LAYOUT_DEFAULTS.gap),
    headerHeight: pick(options.headerHeight, LAYOUT_DEFAULTS.headerHeight),
    groupGap: pick(options.groupGap, LAYOUT_DEFAULTS.groupGap),
  }
}

const UNFILLED_LAST_ROW_COST = Math.log(LAST_ROW_STRETCH) ** 2

function rowCost(h: number, target: number, last: boolean): number {
  const r = h / target
  // A last row that is too short to fill keeps the target height. It costs as much as the most stretched filled
  // last row, so a group prefers a filled last row near the target to a few leftovers.
  if (last && r > LAST_ROW_STRETCH) return UNFILLED_LAST_ROW_COST
  const l = Math.log(r)
  let cost = l * l
  if (r > MAX_ROW_RATIO || r < MIN_ROW_RATIO) cost *= 8
  return cost
}

/**
 * Lays out one day or month group as justified rows. `a` holds the effective aspect of each item of the group.
 */
function justify(a: Float64Array, o: ResolvedLayoutOptions, key: number): GroupLayout {
  const n = a.length
  const W = o.width
  const H = o.targetRowHeight
  const g = o.gap
  const best = new Float64Array(n + 1).fill(Number.POSITIVE_INFINITY)
  const from = new Int32Array(n + 1)
  best[0] = 0
  for (let i = 1; i <= n; i++) {
    let sum = 0
    const last = i === n
    for (let j = i - 1; j >= 0 && i - j <= MAX_ROW_ITEMS; j--) {
      sum += a[j]
      const free = W - g * (i - j - 1)
      if (free <= 0 && i - j > 1) break // not even the gaps fit
      const h = Math.max(free, 1e-6) / sum
      const cost = best[j] + rowCost(h, H, last)
      if (cost < best[i]) {
        best[i] = cost
        from[i] = j
      }
      if (h < H * MIN_ROW_RATIO) break // more items only make the row shorter
    }
  }
  const breaks: number[] = []
  for (let i = n; i > 0; i = from[i]) breaks.push(i)
  breaks.reverse()

  const tileX = new Float32Array(n)
  const tileW = new Float32Array(n)
  const tileRow = new Uint32Array(n)
  const rowTop: number[] = []
  const rowHeight: number[] = []
  const rowFirst: number[] = []
  const rowCount: number[] = []
  let y = o.headerHeight
  let start = 0
  for (let r = 0; r < breaks.length; r++) {
    const end = breaks[r]
    const k = end - start
    let sum = 0
    for (let t = start; t < end; t++) sum += a[t]
    const exact = Math.max(W - g * (k - 1), 1e-6) / sum
    let h = exact
    let fill = true
    if (end === n && exact > H * LAST_ROW_STRETCH) {
      h = H // a short last row: target height, left-aligned
      fill = false
    } else if (exact > H * MAX_ROW_RATIO) {
      h = H * MAX_ROW_RATIO
      fill = false
    }
    const height = Math.max(1, Math.round(h))
    let cum = 0
    for (let t = start; t < end; t++) {
      const x = Math.round(cum)
      cum += a[t] * h + g
      const next = fill && t === end - 1 ? W + g : Math.round(cum)
      tileX[t] = x
      tileW[t] = Math.max(1, next - x - g)
      tileRow[t] = r
    }
    rowTop.push(y)
    rowHeight.push(height)
    rowFirst.push(start)
    rowCount.push(k)
    y += height + g
    start = end
  }
  const rowsHeight = rowHeight.length ? y - g - o.headerHeight : 0
  return {
    key,
    count: n,
    tileX,
    tileW,
    tileRow,
    rowTop,
    rowHeight,
    rowFirst,
    rowCount,
    height: o.headerHeight + rowsHeight + o.groupGap,
    months: null,
  }
}

/** Lays out one year group: square tiles, a new row for each month. `keys` are the group's index keys. */
function squares(keys: ArrayLike<number>, offset: number, n: number, o: ResolvedLayoutOptions, key: number): GroupLayout {
  const W = o.width
  const g = o.gap
  const cols = Math.max(1, Math.floor((W + g) / (o.targetRowHeight + g)))
  const side = Math.max(1, (W - g * (cols - 1)) / cols)
  const height = Math.max(1, Math.round(side))
  const tileX = new Float32Array(n)
  const tileW = new Float32Array(n)
  const tileRow = new Uint32Array(n)
  const rowTop: number[] = []
  const rowHeight: number[] = []
  const rowFirst: number[] = []
  const rowCount: number[] = []
  const months: { key: number; row: number; count: number }[] = []
  let y = o.headerHeight
  let col = cols
  let lastDay = Number.NaN
  let month = Number.NaN
  for (let t = 0; t < n; t++) {
    const day = dayOf(keys[offset + t])
    if (day !== lastDay) {
      lastDay = day
      const [yy, mm] = civilFromDays(day)
      const mk = monthKey(yy, mm)
      if (mk !== month) {
        month = mk
        col = cols // a month starts a new row
        months.push({ key: mk, row: rowTop.length, count: 0 })
      }
    }
    if (col === cols) {
      if (rowTop.length) y += height + g
      rowTop.push(y)
      rowHeight.push(height)
      rowFirst.push(t)
      rowCount.push(0)
      col = 0
    }
    const x = Math.round(col * (side + g))
    const next = col === cols - 1 ? W + g : Math.round((col + 1) * (side + g))
    tileX[t] = x
    tileW[t] = Math.max(1, next - x - g)
    tileRow[t] = rowTop.length - 1
    rowCount[rowCount.length - 1]++
    months[months.length - 1].count++
    col++
  }
  const rowsHeight = rowTop.length ? y + height - o.headerHeight : 0
  return {
    key,
    count: n,
    tileX,
    tileW,
    tileRow,
    rowTop,
    rowHeight,
    rowFirst,
    rowCount,
    height: o.headerHeight + rowsHeight + o.groupGap,
    months,
  }
}

/** The list view: one row per item, all the same height. */
function lines(n: number, o: ResolvedLayoutOptions, key: number): GroupLayout {
  const height = Math.max(1, Math.round(o.targetRowHeight))
  const rowTop: number[] = new Array<number>(n)
  const rowHeight: number[] = new Array<number>(n).fill(height)
  const rowFirst: number[] = new Array<number>(n)
  const rowCount: number[] = new Array<number>(n).fill(1)
  const tileRow = new Uint32Array(n)
  for (let i = 0; i < n; i++) {
    rowTop[i] = o.headerHeight + i * (height + o.gap)
    rowFirst[i] = i
    tileRow[i] = i
  }
  const rowsHeight = n ? n * (height + o.gap) - o.gap : 0
  return {
    key,
    count: n,
    tileX: new Float32Array(n),
    tileW: new Float32Array(n).fill(o.width),
    tileRow,
    rowTop,
    rowHeight,
    rowFirst,
    rowCount,
    height: o.headerHeight + rowsHeight + o.groupGap,
    months: null,
  }
}

/** Bento columns for a content width (04 section 3.4). */
export function bentoColumns(width: number): number {
  return width < 480 ? 2 : width < 768 ? 4 : width < 1280 ? 6 : 8
}

/** Pictures this wide get a two-column tile, and this tall a two-row one. */
const BENTO_WIDE = 1.8
const BENTO_TALL = 0.7

/**
 * Lays out one group as bento tiles of 1x1, 2x1, 1x2 and 2x2 square cells, in one pass. Every item starts at the
 * first free cell at or after the item before it, so reading order (and DOM and keyboard order) is the timeline's
 * order, and no cell is left empty before the last item. The size an item asks for depends on the item alone
 * (favorite, video, shape, a hash of its id). Where a two-column tile does not fit, the one-column tile to its left
 * takes the free cell and the large one moves down; where there is none, the large tile is one column wide.
 */
function bento(aspects: ArrayLike<number>, traits: ArrayLike<number>, offset: number, n: number, o: ResolvedLayoutOptions, key: number): GroupLayout {
  const g = o.gap
  const cols = bentoColumns(o.width)
  const side = Math.max(1, (o.width - g * (cols - 1)) / cols)
  const cell = Math.max(1, Math.round(side))
  /** Taken columns of each grid row, as bits. */
  const taken: number[] = []
  const isFree = (r: number, c: number) => ((taken[r] ?? 0) & (1 << c)) === 0
  const take = (r: number, c: number, w: number, h: number) => {
    const bits = ((1 << w) - 1) << c
    for (let y = r; y < r + h; y++) taken[y] = (taken[y] ?? 0) | bits
  }
  const atRow = new Int32Array(n)
  const atCol = new Uint8Array(n)
  const spanW = new Uint8Array(n)
  const spanH = new Uint8Array(n)
  let row = 0
  let col = 0
  let videos = 0
  const nextFree = () => {
    while (!isFree(row, col)) {
      if (++col === cols) {
        col = 0
        row++
      }
    }
  }
  for (let i = 0; i < n; i++) {
    const trait = traits[offset + i] ?? 0
    const aspect = aspectOf(aspects[offset + i]) ?? UNKNOWN_ASPECT
    let w = 1
    let h = 1
    if (trait & TRAIT_FAVORITE) w = h = 2
    else if (trait & TRAIT_VIDEO) {
      w = 2
      h = videos === 0 ? 2 : 1
    } else if (aspect >= BENTO_WIDE) w = 2
    else if (aspect <= BENTO_TALL) h = cols > 2 ? 2 : 1
    else if (trait & TRAIT_FEATURE) w = h = 2
    if (trait & TRAIT_VIDEO) videos++
    nextFree()
    if (w === 2 && !(col + 1 < cols && isFree(row, col + 1))) {
      const p = i - 1
      if (p >= 0 && atRow[p] === row && spanW[p] === 1 && atCol[p] === col - 1) {
        spanW[p] = 2
        take(row, col, 1, spanH[p])
        nextFree()
      }
      if (!(col + 1 < cols && isFree(row, col + 1))) {
        w = 1
        if (h === 2 && aspect >= 1) h = 1
      }
    }
    atRow[i] = row
    atCol[i] = col
    spanW[i] = w
    spanH[i] = h
    take(row, col, w, h)
  }

  const tileX = new Float32Array(n)
  const tileW = new Float32Array(n)
  const tileH = new Float32Array(n)
  const tileRow = new Uint32Array(n)
  const rowTop: number[] = []
  const rowHeight: number[] = []
  const rowFirst: number[] = []
  const rowCount: number[] = []
  const edge = (c: number) => (c === cols ? Math.round(o.width) + g : Math.round(c * (side + g)))
  for (let i = 0; i < n; i++) {
    const height = spanH[i] * cell + (spanH[i] - 1) * g
    if (i === 0 || atRow[i] !== atRow[i - 1]) {
      rowTop.push(o.headerHeight + atRow[i] * (cell + g))
      rowHeight.push(height)
      rowFirst.push(i)
      rowCount.push(0)
    }
    const r = rowTop.length - 1
    rowHeight[r] = Math.max(rowHeight[r], height)
    rowCount[r]++
    tileRow[i] = r
    tileX[i] = edge(atCol[i])
    tileW[i] = Math.max(1, edge(atCol[i] + spanW[i]) - tileX[i] - g)
    tileH[i] = height
  }
  const rowsHeight = taken.length ? taken.length * (cell + g) - g : 0
  return {
    key,
    count: n,
    tileX,
    tileW,
    tileH,
    tileRow,
    rowTop,
    rowHeight,
    rowFirst,
    rowCount,
    height: o.headerHeight + rowsHeight + o.groupGap,
    months: null,
  }
}

export class LayoutEngine {
  private keys: number[] = []
  private aspects: number[] = []
  private traits: number[] = []
  private options: ResolvedLayoutOptions | null = null
  private groups: GroupLayout[] = []
  /** First item of each group; kept in step with `groups`. */
  private starts: number[] = []
  private version = 0
  private groupKey: (key: number) => number = groupKeyFn('day')

  get size(): number {
    return this.keys.length
  }

  /** Replaces the items. Returns a layout when options are set, else null. */
  load(keys: ArrayLike<number>, aspects: ArrayLike<number>, traits?: ArrayLike<number>): LayoutResult | null {
    if (keys.length !== aspects.length) throw new Error('keys and aspects differ in length')
    this.keys = Array.from(keys)
    this.aspects = Array.from(aspects)
    this.traits = traits ? Array.from(traits) : new Array<number>(keys.length).fill(0)
    return this.options ? this.relayout() : null
  }

  /** Sets width, row height and mode, and lays everything out. */
  setOptions(options: LayoutOptions): LayoutResult {
    this.options = resolveOptions(options)
    this.groupKey = groupKeyFn(this.options.mode)
    return this.relayout()
  }

  /** Applies patches in order (each position is in the list as the previous operations left it). */
  apply(ops: readonly PatchOp[]): LayoutResult | null {
    if (!this.options || ops.length > BULK_PATCH) {
      for (const op of ops) this.applyData(op)
      return this.options ? this.relayout() : null
    }
    for (let i = 0; i < ops.length; i++) {
      if (!this.applyOne(ops[i])) {
        // Not a single-group change (an item placed inside another day's run): the data is in, the groups are
        // stale, so apply the rest and lay everything out.
        for (const rest of ops.slice(i + 1)) this.applyData(rest)
        return this.relayout()
      }
    }
    return this.flatten()
  }

  /** Lays out every group again. */
  relayout(): LayoutResult {
    this.requireOptions()
    this.groups = []
    this.starts = []
    const n = this.keys.length
    let start = 0
    while (start < n) {
      const key = this.groupKey(this.keys[start])
      let end = start + 1
      while (end < n && this.groupKey(this.keys[end]) === key) end++
      this.starts.push(start)
      this.groups.push(this.layoutGroup(start, end - start, key))
      start = end
    }
    return this.flatten()
  }

  private requireOptions(): ResolvedLayoutOptions {
    if (!this.options) throw new Error('setOptions first')
    return this.options
  }

  private layoutGroup(start: number, count: number, key: number): GroupLayout {
    const o = this.requireOptions()
    if (o.style === 'list') return lines(count, o, key)
    if (o.style === 'bento') return bento(this.aspects, this.traits, start, count, o, key)
    if (o.mode === 'year') return squares(this.keys, start, count, o, key)
    const maxAspect = Math.max(MIN_ASPECT, o.width / (o.targetRowHeight * MIN_ROW_RATIO))
    const a = new Float64Array(count)
    for (let i = 0; i < count; i++) {
      const ratio = aspectOf(this.aspects[start + i]) ?? UNKNOWN_ASPECT
      a[i] = Math.min(maxAspect, Math.max(MIN_ASPECT, ratio))
    }
    return justify(a, o, key)
  }

  private applyData(op: PatchOp) {
    if (op.type === 'insert') {
      this.keys.splice(op.position, 0, op.key)
      this.aspects.splice(op.position, 0, op.aspect)
      this.traits.splice(op.position, 0, op.traits ?? 0)
    } else if (op.type === 'remove') {
      this.keys.splice(op.position, 1)
      this.aspects.splice(op.position, 1)
      this.traits.splice(op.position, 1)
    } else {
      this.keys[op.position] = op.key
      this.aspects[op.position] = op.aspect
      if (op.traits !== undefined) this.traits[op.position] = op.traits
    }
  }

  /** The group holding `position` (the last group whose start is at or before it). */
  private groupAt(position: number): number {
    let lo = 0
    let hi = this.starts.length - 1
    while (lo < hi) {
      const mid = (lo + hi + 1) >> 1
      if (this.starts[mid] <= position) lo = mid
      else hi = mid - 1
    }
    return lo
  }

  private shiftStarts(from: number, delta: number) {
    for (let g = from; g < this.starts.length; g++) this.starts[g] += delta
  }

  private relayoutGroup(g: number) {
    const group = this.groups[g]
    this.groups[g] = this.layoutGroup(this.starts[g], group.count, group.key)
  }

  /** One operation touching one group. False when it cannot be done that way; the data is changed either way. */
  private applyOne(op: PatchOp): boolean {
    const n = this.keys.length
    if (op.position < 0 || op.position > n || (op.type !== 'insert' && op.position >= n)) {
      throw new RangeError(`position ${op.position} out of range`)
    }
    if (op.type === 'update') {
      const g = this.groupAt(op.position)
      if (this.groupKey(op.key) === this.groups[g].key) {
        this.applyData(op)
        this.relayoutGroup(g)
        return true
      }
      return this.applyOne({ type: 'remove', position: op.position }) &&
        this.applyOne({ type: 'insert', position: op.position, key: op.key, aspect: op.aspect, traits: op.traits })
    }
    if (op.type === 'remove') {
      const g = this.groupAt(op.position)
      this.applyData(op)
      const group = this.groups[g]
      if (group.count === 1) {
        this.groups.splice(g, 1)
        this.starts.splice(g, 1)
        this.shiftStarts(g, -1)
      } else {
        group.count--
        this.shiftStarts(g + 1, -1)
        this.relayoutGroup(g)
      }
      return true
    }
    // insert
    const key = this.groupKey(op.key)
    if (this.groups.length === 0) {
      this.applyData(op)
      this.starts.push(0)
      this.groups.push(this.layoutGroup(0, 1, key))
      return true
    }
    const g = this.groupAt(op.position)
    const start = this.starts[g]
    const end = start + this.groups[g].count
    let target = -1
    if (this.groups[g].key === key) target = g
    else if (op.position === start && g > 0 && this.groups[g - 1].key === key) target = g - 1
    else if (op.position === end && g + 1 < this.groups.length && this.groups[g + 1].key === key) target = g + 1
    if (target >= 0) {
      this.applyData(op)
      this.groups[target].count++
      this.shiftStarts(target + 1, 1)
      this.relayoutGroup(target)
      return true
    }
    if (op.position !== start && op.position !== end) {
      this.applyData(op) // it would split a group: the caller lays everything out
      return false
    }
    const at = op.position === start ? g : g + 1
    this.applyData(op)
    this.groups.splice(at, 0, { key, count: 1 } as GroupLayout)
    this.starts.splice(at, 0, op.position)
    this.shiftStarts(at + 1, 1)
    this.relayoutGroup(at)
    return true
  }

  /** Builds the flat arrays from the groups: a copy, no layout. */
  private flatten(): LayoutResult {
    const o = this.requireOptions()
    const G = this.groups.length
    let n = 0
    let R = 0
    for (const group of this.groups) {
      n += group.count
      R += group.rowTop.length
    }
    const tileX = new Float32Array(n)
    const tileWidth = new Float32Array(n)
    const tileHeight = new Float32Array(n)
    const tileRow = new Uint32Array(n)
    const rowTop = new Float64Array(R)
    const rowHeight = new Float32Array(R)
    const rowFirst = new Uint32Array(R)
    const rowCount = new Uint32Array(R)
    const rowGroup = new Uint32Array(R)
    const groupKey = new Int32Array(G)
    const groupStart = new Uint32Array(G)
    const groupCount = new Uint32Array(G)
    const groupTop = new Float64Array(G)
    const groupHeight = new Float64Array(G)
    const groupFirstRow = new Uint32Array(G)
    const groupRowCount = new Uint32Array(G)
    const months: { key: number; top: number; count: number }[] = []
    let top = 0
    let tile = 0
    let row = 0
    for (let gi = 0; gi < G; gi++) {
      const group = this.groups[gi]
      const rows = group.rowTop.length
      groupKey[gi] = group.key
      groupStart[gi] = tile
      groupCount[gi] = group.count
      groupTop[gi] = top
      groupHeight[gi] = group.height
      groupFirstRow[gi] = row
      groupRowCount[gi] = rows
      for (let r = 0; r < rows; r++) {
        rowTop[row + r] = top + group.rowTop[r]
        rowHeight[row + r] = group.rowHeight[r]
        rowFirst[row + r] = tile + group.rowFirst[r]
        rowCount[row + r] = group.rowCount[r]
        rowGroup[row + r] = gi
      }
      tileX.set(group.tileX, tile)
      tileWidth.set(group.tileW, tile)
      if (group.tileH) tileHeight.set(group.tileH, tile)
      else for (let t = 0; t < group.count; t++) tileHeight[tile + t] = group.rowHeight[group.tileRow[t]]
      for (let t = 0; t < group.count; t++) tileRow[tile + t] = row + group.tileRow[t]
      if (group.months) {
        for (const m of group.months) months.push({ key: m.key, top: top + group.rowTop[m.row], count: m.count })
      } else if (o.mode === 'flat') {
        // Not by date: no month table (and no scrubber labels).
      } else {
        const mk = monthOfGroup(group.key, o.mode)
        const prev = months[months.length - 1]
        if (prev && prev.key === mk) prev.count += group.count
        else months.push({ key: mk, top, count: group.count })
      }
      top += group.height
      tile += group.count
      row += rows
    }
    return {
      version: ++this.version,
      options: o,
      count: n,
      totalHeight: top,
      tileX,
      tileWidth,
      tileHeight,
      tileRow,
      rowTop,
      rowHeight,
      rowFirst,
      rowCount,
      rowGroup,
      groupKey,
      groupStart,
      groupCount,
      groupTop,
      groupHeight,
      groupFirstRow,
      groupRowCount,
      monthKey: Int32Array.from(months, (m) => m.key),
      monthTop: Float64Array.from(months, (m) => m.top),
      monthCount: Uint32Array.from(months, (m) => m.count),
    }
  }
}
