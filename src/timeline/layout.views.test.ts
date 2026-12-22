import { describe, expect, it } from 'vitest'
import { columns, syntheticLibrary } from '../test/timeline'
import { FLAG_FAVORITE, FLAG_VIDEO, keyFromIso, quantizeAspect, TRAIT_FAVORITE, TRAIT_FEATURE, TRAIT_VIDEO, traitsOf, uuidBytes, type IndexEntry } from './format'
import { bentoColumns, LayoutEngine, type LayoutOptions, type LayoutResult, type PatchOp } from './layout'
import { moveInLayout } from './navigation'

/** The layouts of the list and the bento grid (OP-038). */

const traitsFor = (entries: readonly IndexEntry[]) => Uint8Array.from(entries, (e) => traitsOf(e.flags, uuidBytes(e.id), 0))

function laidOut(entries: readonly IndexEntry[], options: LayoutOptions, traits = traitsFor(entries)): LayoutResult {
  const engine = new LayoutEngine()
  const { keys, aspects } = columns(entries)
  engine.load(keys, aspects, traits)
  return engine.setOptions(options)
}

const BENTO: LayoutOptions = { width: 1100, targetRowHeight: 180, mode: 'month', style: 'bento', gap: 8, headerHeight: 48, groupGap: 16 }

/** 500 photos with favorites among them. */
const fixtures = () => syntheticLibrary(500, 38).map((e, i) => (i % 23 === 0 ? { ...e, flags: e.flags | FLAG_FAVORITE } : e))

const tile = (r: LayoutResult, i: number) => ({ x: r.tileX[i], y: r.rowTop[r.tileRow[i]], w: r.tileWidth[i], h: r.tileHeight[i] })

/** Tiles of whole cells, none overlapping, in reading order, and no empty cell before a group's last item. */
function bentoProblems(r: LayoutResult): string[] {
  const problems: string[] = []
  const cols = bentoColumns(r.options.width)
  const side = (r.options.width - r.options.gap * (cols - 1)) / cols
  const cell = Math.round(side)
  const step = cell + r.options.gap
  for (let g = 0; g < r.groupKey.length; g++) {
    const taken = new Set<number>()
    let lastStart = -1
    let lastTop = 0
    for (let i = r.groupStart[g]; i < r.groupStart[g] + r.groupCount[g]; i++) {
      const t = tile(r, i)
      const col = Math.round(t.x / (side + r.options.gap))
      const row = Math.round((t.y - r.groupTop[g] - r.options.headerHeight) / step)
      const w = Math.round((t.w + r.options.gap) / (side + r.options.gap))
      const h = Math.round((t.h + r.options.gap) / step)
      if (![1, 2].includes(w) || ![1, 2].includes(h)) problems.push(`tile ${i} is ${w}x${h}`)
      if (col + w > cols) problems.push(`tile ${i} overflows`)
      const start = row * cols + col
      // Reading order is the items' order.
      if (start <= lastStart) problems.push(`tile ${i} is before tile ${i - 1}`)
      lastStart = start
      lastTop = start
      for (let y = row; y < row + h; y++) {
        for (let x = col; x < col + w; x++) {
          if (taken.has(y * cols + x)) problems.push(`tile ${i} overlaps at ${y},${x}`)
          taken.add(y * cols + x)
        }
      }
    }
    for (let c = 0; c < lastTop; c++) if (!taken.has(c)) problems.push(`group ${g} has a hole at cell ${c}`)
  }
  return problems
}

describe('bento', () => {
  it('has 2, 4, 6 and 8 columns by width', () => {
    expect([360, 480, 768, 1279, 1280].map(bentoColumns)).toEqual([2, 4, 6, 6, 8])
  })

  it('packs 500 fixtures with no holes, in reading order, the same way every time', () => {
    for (const width of [360, 700, 1100, 1600]) {
      const r = laidOut(fixtures(), { ...BENTO, width })
      expect(bentoProblems(r)).toEqual([])
      const again = laidOut(fixtures(), { ...BENTO, width })
      expect(Array.from(again.tileX)).toEqual(Array.from(r.tileX))
      expect(Array.from(again.tileHeight)).toEqual(Array.from(r.tileHeight))
      expect(Array.from(again.rowTop)).toEqual(Array.from(r.rowTop))
    }
  })

  it('places the same 500 fixtures the same way in every engine at the same width', () => {
    // A checksum of every position: e2e/views.spec.ts compares the same arrangement across browsers.
    const r = laidOut(fixtures(), BENTO)
    let sum = 0
    for (let i = 0; i < r.count; i++) {
      const t = tile(r, i)
      sum = (Math.imul(sum, 31) + t.x + 7 * t.y + 13 * t.w + 17 * t.h) | 0
    }
    expect({ count: r.count, height: r.totalHeight, sum }).toMatchInlineSnapshot(`
      {
        "count": 500,
        "height": 27604,
        "sum": -459484709,
      }
    `)
  })

  it('gives each item the size its favorite, video, shape and id ask for', () => {
    const at = (i: number, ratio: number, flags = 0): IndexEntry => ({
      id: `00000000-0000-4000-8000-${String(i).padStart(12, '0')}`,
      key: keyFromIso('2024-05-01T12:00:00') - i,
      aspect: quantizeAspect(Math.round(ratio * 1000), 1000),
      color: 0,
      flags,
      durationMs: 0,
    })
    // At 8 columns everything here fits in the first rows.
    const size = (entries: IndexEntry[], traits: number[]) => {
      const r = laidOut(entries, { ...BENTO, width: 1608 }, Uint8Array.from(traits))
      const side = (1608 - 7 * 8) / 8
      return entries.map((_, i) => `${Math.round((r.tileWidth[i] + 8) / (side + 8))}x${Math.round((r.tileHeight[i] + 8) / (Math.round(side) + 8))}`)
    }
    const entries = [at(0, 1.5, FLAG_FAVORITE), at(1, 1.5, FLAG_VIDEO), at(2, 1.5, FLAG_VIDEO), at(3, 2), at(4, 0.5), at(5, 1.5), at(6, 1.5)]
    const traits = [TRAIT_FAVORITE, TRAIT_VIDEO, TRAIT_VIDEO, 0, 0, 0, TRAIT_FEATURE]
    expect(size(entries, traits)).toEqual(['2x2', '2x2', '2x1', '2x1', '1x2', '1x1', '2x2'])
    // Where a large tile does not fit at the end of a row, the small one before it takes the free cell.
    const tight = [at(0, 1.5, FLAG_FAVORITE), at(1, 1.5, FLAG_FAVORITE), at(2, 1.5, FLAG_FAVORITE), at(3, 1.5), at(4, 1.5, FLAG_FAVORITE)]
    expect(size(tight, [1, 1, 1, 0, 1])).toEqual(['2x2', '2x2', '2x2', '2x1', '2x2'])
  })

  it('at two columns makes tall items square and keeps large ones full width', () => {
    const entries = syntheticLibrary(200, 3)
    const r = laidOut(entries, { ...BENTO, width: 360 })
    expect(bentoProblems(r)).toEqual([])
    const cell = Math.round((360 - 8) / 2)
    for (let i = 0; i < r.count; i++) if (r.tileWidth[i] < cell + 8) expect(r.tileHeight[i]).toBe(cell)
  })

  it('promotes about one item in seven by its id', () => {
    const traits = traitsFor(syntheticLibrary(7000))
    const share = traits.filter((t) => t & TRAIT_FEATURE).length / traits.length
    expect(share).toBeGreaterThan(0.12)
    expect(share).toBeLessThan(0.17)
  })

  it('patches to the same layout as laying everything out again', () => {
    const entries = syntheticLibrary(300, 5)
    const engine = new LayoutEngine()
    const { keys, aspects } = columns(entries)
    engine.load(keys, aspects, traitsFor(entries))
    engine.setOptions(BENTO)
    const data = entries.slice()
    // Favorite one, remove one, add one.
    data[40] = { ...data[40]!, flags: data[40]!.flags | FLAG_FAVORITE }
    const ops: PatchOp[] = [{ type: 'update', position: 40, key: data[40]!.key, aspect: data[40]!.aspect, traits: traitsFor([data[40]!])[0] }]
    data.splice(100, 1)
    ops.push({ type: 'remove', position: 100 })
    const added = { ...data[200]!, id: '00000000-0000-4000-8000-000000009999' }
    data.splice(200, 0, added)
    ops.push({ type: 'insert', position: 200, key: added.key, aspect: added.aspect, traits: traitsFor([added])[0] })
    const patched = engine.apply(ops)!
    const full = laidOut(data, BENTO)
    for (const name of ['tileX', 'tileWidth', 'tileHeight', 'tileRow', 'rowTop', 'rowFirst', 'rowCount', 'groupTop'] as const) {
      expect(Array.from(patched[name])).toEqual(Array.from(full[name]))
    }
  })

  it('moves up and down to the tile above and below', () => {
    const r = laidOut(fixtures(), BENTO)
    for (let i = 0; i < 100; i++) {
      const down = moveInLayout(r, i, 'ArrowDown')
      if (down !== i) expect(tile(r, down).y).toBeGreaterThanOrEqual(tile(r, i).y + tile(r, i).h - 1)
      const up = moveInLayout(r, i, 'ArrowUp')
      if (up !== i) expect(tile(r, up).y + tile(r, up).h).toBeLessThanOrEqual(tile(r, i).y + 1)
    }
  })
})

describe('list', () => {
  it('is one row per item, all the same height, under the column header', () => {
    const entries = syntheticLibrary(1000)
    const r = laidOut(entries, { width: 900, targetRowHeight: 48, mode: 'flat', style: 'list', gap: 0, headerHeight: 44, groupGap: 0 })
    expect(r.rowTop.length).toBe(1000)
    expect(r.rowTop[0]).toBe(44)
    expect(r.rowTop[999]).toBe(44 + 999 * 48)
    expect(r.totalHeight).toBe(44 + 1000 * 48)
    expect(Array.from(r.rowFirst.slice(0, 3))).toEqual([0, 1, 2])
    expect(r.monthKey.length).toBe(0)
  })
})
