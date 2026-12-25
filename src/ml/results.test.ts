import { describe, expect, it, vi } from 'vitest'
import type { AssetRow } from '../store/api'
import { ResultsLoader } from './results'
import type { SearchItem } from './types'

const id = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const item = (n: number, match: SearchItem['match']): SearchItem => ({
  match,
  asset: {
    id: id(n),
    kind: 'photo',
    fileName: `IMG_${n}.jpg`,
    sortKey: `2024-03-${String(n).padStart(2, '0')}T10:00:00.000000`,
    takenAt: { local: `2024-03-${String(n).padStart(2, '0')}T10:00:00`, tzOffsetMin: null, source: 'exif' },
    uploadedAt: '2024-04-01T00:00:00Z',
    width: 400,
    height: 300,
    favorite: false,
    mine: true,
  } as unknown as AssetRow,
})
const answer = (...items: SearchItem[]) => ({ items, indexed: 3, total: 3, ready: true })
const ids = (loader: ResultsLoader) => Array.from({ length: loader.index!.count }, (_, i) => loader.index!.idAt(i))

describe('ResultsLoader', () => {
  it('keeps the order of the answer, in three groups, and the capture times', () => {
    const loader = new ResultsLoader({}, answer(item(2, 'name'), item(5, 'text'), item(9, 'strong'), item(4, 'weak'), item(7, 'weak')))
    expect(ids(loader)).toEqual([2, 9, 5, 4, 7].map(id))
    const { keys } = loader.index!.layoutColumns()
    expect(keys[0]).toBe(keys[1])
    expect(keys[3]).toBe(keys[4])
    expect(keys[1]).toBeGreaterThan(keys[2]!)
    expect(keys[2]).toBeGreaterThan(keys[3]!)
    expect(loader.index!.keys[0]).not.toBe(keys[0])
    expect([2, 9, 5, 4].map((n) => loader.groups.get(id(n)))).toEqual(['best', 'best', 'text', 'weaker'])
  })

  it('loses what leaves the library and takes it back in its place', () => {
    const loader = new ResultsLoader({}, answer(item(2, 'name'), item(9, 'strong'), item(4, 'weak')))
    const heard = vi.fn()
    loader.subscribe(heard)
    loader.removeIds([id(9)])
    expect(ids(loader)).toEqual([2, 4].map(id))
    loader.bringBack([id(1)])
    expect(ids(loader)).toEqual([2, 4].map(id))
    loader.bringBack([id(9)])
    expect(ids(loader)).toEqual([2, 9, 4].map(id))
    expect(heard).toHaveBeenLastCalledWith(expect.objectContaining({ type: 'reset' }))
  })

  it('is not asked for again when the library changes', () => {
    const fetched = vi.spyOn(globalThis, 'fetch')
    const loader = new ResultsLoader({}, answer(item(2, 'name')))
    loader.schedule('sync')
    expect(ids(loader)).toEqual([id(2)])
    expect(fetched).not.toHaveBeenCalled()
  })
})
