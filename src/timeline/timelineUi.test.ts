import { describe, expect, it, vi } from 'vitest'
import { columns, uuidFrom } from '../test/timeline'
import { encodeIndex, FLAG_FAVORITE, FLAG_FOREIGN, keyFromIso, MEDIA_TYPE, quantizeAspect, type IndexEntry } from './format'
import { dayOf } from './groups'
import { TimelineIndexLoader, type LoaderEvent } from './indexLoader'
import { TimelineIndexStore } from './indexStore'
import { groupLabel, monthLabel, tileDate } from './labels'
import { LayoutEngine, type LayoutOptions, type LayoutResult, type PatchOp } from './layout'
import { moveInLayout } from './navigation'
import { TimelineSnapshot } from './snapshot'

const entry = (n: number, key: string, ratio = 1.5, flags = 0): IndexEntry => ({
  id: uuidFrom(n),
  key: keyFromIso(key),
  aspect: quantizeAspect(Math.round(ratio * 1000), 1000),
  color: n,
  flags,
  durationMs: 0,
})

/** n entries, newest first, `perDay` a day back from 31 December 2024. */
function library(n: number, perDay: number, ratio = (i: number) => [1.5, 0.67, 1, 2][i % 4]): IndexEntry[] {
  return Array.from({ length: n }, (_, i) => {
    const day = new Date(Date.UTC(2024, 11, 31) - Math.floor(i / perDay) * 86_400_000).toISOString().slice(0, 10)
    const minute = 59 - (i % perDay)
    return entry(n - i, `${day}T10:${String(minute).padStart(2, '0')}:00`, ratio(i))
  })
}

function laidOut(entries: readonly IndexEntry[], options: Partial<LayoutOptions> = {}): LayoutResult {
  const engine = new LayoutEngine()
  const { keys, aspects } = columns(entries)
  engine.load(keys, aspects)
  return engine.setOptions({ width: 1000, targetRowHeight: 180, mode: 'day', gap: 4, headerHeight: 48, groupGap: 16, ...options })
}

function storeOf(entries: readonly IndexEntry[]): TimelineIndexStore {
  return TimelineIndexStore.fromPayload(encodeIndex(entries, 7))
}

describe('moveInLayout', () => {
  const entries = library(40, 10)
  const layout = laidOut(entries)
  const rowOf = (i: number) => layout.tileRow[i]
  const centre = (i: number) => layout.tileX[i] + layout.tileWidth[i] / 2

  it('steps left and right in reading order, across rows, and stops at the ends', () => {
    expect(moveInLayout(layout, 0, 'ArrowLeft')).toBe(0)
    expect(moveInLayout(layout, 0, 'ArrowRight')).toBe(1)
    const lastOfRow = layout.rowFirst[0] + layout.rowCount[0] - 1
    expect(moveInLayout(layout, lastOfRow, 'ArrowRight')).toBe(lastOfRow + 1)
    expect(rowOf(lastOfRow + 1)).toBe(1)
    expect(moveInLayout(layout, 39, 'ArrowRight')).toBe(39)
  })

  it('goes up and down to the tile whose centre is nearest, also across group headers', () => {
    for (let i = 0; i < 40; i++) {
      const down = moveInLayout(layout, i, 'ArrowDown')
      if (rowOf(i) === layout.rowTop.length - 1) {
        expect(down).toBe(i)
        continue
      }
      expect(rowOf(down)).toBe(rowOf(i) + 1)
      const first = layout.rowFirst[rowOf(down)]
      const distances = Array.from({ length: layout.rowCount[rowOf(down)] }, (_, k) => Math.abs(centre(first + k) - centre(i)))
      expect(Math.abs(centre(down) - centre(i))).toBe(Math.min(...distances))
      // And back up lands in the row it came from.
      expect(rowOf(moveInLayout(layout, down, 'ArrowUp'))).toBe(rowOf(i))
    }
    expect(moveInLayout(layout, 0, 'ArrowUp')).toBe(0)
  })

  it('Home and End: the row, or with Ctrl the timeline; Alt+arrows: the groups', () => {
    const r = rowOf(15)
    expect(moveInLayout(layout, 15, 'Home')).toBe(layout.rowFirst[r])
    expect(moveInLayout(layout, 15, 'End')).toBe(layout.rowFirst[r] + layout.rowCount[r] - 1)
    expect(moveInLayout(layout, 15, 'Home', { toEnds: true })).toBe(0)
    expect(moveInLayout(layout, 15, 'End', { toEnds: true })).toBe(39)
    // Groups of 10: up goes to the group's first item, then the previous group's.
    expect(moveInLayout(layout, 15, 'ArrowUp', { byGroup: true })).toBe(10)
    expect(moveInLayout(layout, 10, 'ArrowUp', { byGroup: true })).toBe(0)
    expect(moveInLayout(layout, 15, 'ArrowDown', { byGroup: true })).toBe(20)
    expect(moveInLayout(layout, 35, 'ArrowDown', { byGroup: true })).toBe(35)
  })

  it('PageDown and PageUp move about a viewport', () => {
    const big = laidOut(library(400, 20))
    const down = moveInLayout(big, 0, 'PageDown', { pageHeight: 700 })
    const y = big.rowTop[big.tileRow[down]]
    expect(y).toBeGreaterThan(500)
    expect(y).toBeLessThan(950)
    expect(moveInLayout(big, down, 'PageUp', { pageHeight: 700 })).toBeLessThan(down)
    expect(big.tileRow[moveInLayout(big, 5, 'PageUp', { pageHeight: 700 })]).toBe(0)
    expect(big.tileRow[moveInLayout(big, 390, 'PageDown', { pageHeight: 100_000 })]).toBe(big.rowTop.length - 1)
  })

  it('is safe on an empty layout and an index out of range', () => {
    expect(moveInLayout(laidOut([]), 0, 'ArrowDown')).toBe(0)
    expect(moveInLayout(layout, 99, 'ArrowDown')).toBe(0)
  })
})

describe('TimelineSnapshot', () => {
  it('copies the columns: later changes to the index do not show in it', () => {
    const entries = [entry(3, '2024-05-03T10:00:00', 1.5, FLAG_FAVORITE), entry(2, '2024-05-02T10:00:00', 1, FLAG_FOREIGN), entry(1, '2024-05-01T10:00:00')]
    const index = storeOf(entries)
    const snapshot = TimelineSnapshot.of(index)
    index.removeAt(0)
    expect(index.count).toBe(2)
    expect(snapshot.count).toBe(3)
    expect(snapshot.idAt(0)).toBe(uuidFrom(3))
    expect(snapshot.colors[1]).toBe(2)
    expect(snapshot.isFavorite(0)).toBe(true)
    expect(snapshot.isForeign(1)).toBe(true)
    expect(snapshot.isForeign(0)).toBe(false)
  })

  it('finds ids by a scan, then by a map; the order is made once', () => {
    const snapshot = TimelineSnapshot.of(storeOf(library(50, 5)))
    expect(snapshot.find(uuidFrom(50))).toBe(0)
    expect(snapshot.find(uuidFrom(1))).toBe(49)
    expect(snapshot.find(uuidFrom(999))).toBe(-1)
    expect(snapshot.find('not a uuid')).toBe(-1)
    expect(snapshot.positionOf(uuidFrom(25))).toBe(25)
    expect(snapshot.find(uuidFrom(24))).toBe(26)
    const order = snapshot.order()
    expect(order).toHaveLength(50)
    expect(snapshot.order()).toBe(order)
    expect(snapshot.idAt(10)).toBe(order[10])
    expect(TimelineSnapshot.empty().count).toBe(0)
  })
})

describe('removing items at once', () => {
  it('TimelineIndexStore.removeIds compacts in one pass and returns the positions, highest first', () => {
    const index = storeOf(library(10, 10))
    const gone = new Set([uuidFrom(10), uuidFrom(5), uuidFrom(1), uuidFrom(77)])
    expect(index.removeIds(gone)).toEqual([9, 5, 0])
    expect(index.count).toBe(7)
    expect(Array.from({ length: 7 }, (_, i) => index.idAt(i))).toEqual([9, 8, 7, 6, 4, 3, 2].map(uuidFrom))
    expect(index.indexOf(uuidFrom(4))).toBe(4)
    expect(index.entryAt(4).color).toBe(4)
  })

  it('TimelineIndexLoader.removeIds emits one patch that a layout can apply, for a few ids or many', async () => {
    for (const many of [false, true]) {
      const entries = library(100, 10)
      const fetchImpl = vi.fn(async () => new Response(encodeIndex(entries, 7), { status: 200, headers: { ETag: '"a"', 'Content-Type': MEDIA_TYPE } }))
      const loader = new TimelineIndexLoader({ filter: {}, fetchImpl: fetchImpl as unknown as typeof fetch, events: null })
      await loader.load()
      const engine = new LayoutEngine()
      const { keys, aspects } = loader.index!.layoutColumns()
      engine.load(keys, aspects)
      engine.setOptions({ width: 1000, targetRowHeight: 180, mode: 'day' })
      const events: LoaderEvent[] = []
      loader.subscribe((e) => events.push(e))
      const ids = many ? Array.from({ length: 40 }, (_, i) => uuidFrom(100 - 2 * i)) : [uuidFrom(100), uuidFrom(50), uuidFrom(3)]
      loader.removeIds([...ids, uuidFrom(1000)])
      expect(events).toHaveLength(1)
      const ops = (events[0] as { type: 'patch'; ops: PatchOp[] }).ops
      expect(ops).toHaveLength(ids.length)
      expect(loader.index!.count).toBe(100 - ids.length)
      const result = engine.apply(ops)!
      expect(result.count).toBe(100 - ids.length)
      // Nothing to remove: no event.
      loader.removeIds([uuidFrom(1000)])
      expect(events).toHaveLength(1)
    }
  })

  it('concurrent loads share one request', async () => {
    const fetchImpl = vi.fn(async () => new Response(encodeIndex(library(3, 3), 7), { status: 200, headers: { ETag: '"a"', 'Content-Type': MEDIA_TYPE } }))
    const loader = new TimelineIndexLoader({ filter: {}, fetchImpl: fetchImpl as unknown as typeof fetch, events: null })
    const [a, b] = await Promise.all([loader.load(), loader.load()])
    expect(a).toBe(b)
    expect(fetchImpl).toHaveBeenCalledTimes(1)
  })
})

describe('labels', () => {
  it('formats the group headers, tile dates and months in UTC, whatever the zone', () => {
    const key = keyFromIso('2024-12-14T23:30:00')
    const day = dayOf(key)
    expect(groupLabel(day, 'day')).toBe('Sat, Dec 14, 2024')
    expect(groupLabel(2024 * 12 + 11, 'month')).toBe('December 2024')
    expect(groupLabel(2024, 'year')).toBe('2024')
    expect(tileDate(key)).toBe('Dec 14, 2024')
    expect(monthLabel(2024 * 12)).toBe('January 2024')
    expect(monthLabel(2024 * 12, true)).toBe('Jan 2024')
  })
})
