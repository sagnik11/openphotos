import { beforeEach, describe, expect, it } from 'vitest'
import { DEFAULT_PREFS, ariaSort, cameraLabel, gridTemplate, nextSort, readPrefs, visibleColumns } from '../components/listColumns'
import { decideViewMode, parseViewMode, readViewMode, writeViewMode, type Arrival } from './viewMode'

const arrive = (over: Partial<Arrival>) =>
  decideViewMode({ param: null, previous: null, destination: 'photos', navigation: 'PUSH', remembered: 'list', ...over })
const was = (mode: 'timeline' | 'list', destination = 'photos') => ({ mode, destination, locationKey: 'k' })

describe('view state', () => {
  beforeEach(() => localStorage.clear())

  it('reads only the known views', () => {
    expect([parseViewMode('list'), parseViewMode('bento'), parseViewMode('timeline'), parseViewMode('grid'), parseViewMode(null)]).toEqual([
      'list',
      'bento',
      'timeline',
      null,
      null,
    ])
  })

  it('remembers the view per kind of page', () => {
    expect(readViewMode('photos')).toBe('timeline')
    writeViewMode('albums', 'bento')
    expect(readViewMode('albums')).toBe('bento')
    expect(readViewMode('photos')).toBe('timeline')
  })

  it('lets the URL win, and otherwise the remembered view on arrival', () => {
    expect(arrive({ param: 'bento' })).toBe('bento')
    expect(arrive({ navigation: 'POP' })).toBe('list')
    expect(arrive({ previous: was('timeline', 'favorites') })).toBe('list')
  })

  it('shows the timeline when Back reaches an address without a view', () => {
    expect(arrive({ previous: was('list'), navigation: 'POP' })).toBe('timeline')
  })

  it('keeps the view through a filter change or a link to the same page', () => {
    expect(arrive({ previous: was('timeline') })).toBe('timeline')
    expect(arrive({ previous: was('list') })).toBe('list')
    // A switch to the timeline has remembered it already.
    expect(arrive({ previous: was('list'), remembered: 'timeline' })).toBe('timeline')
  })
})

describe('list columns', () => {
  beforeEach(() => localStorage.clear())

  it('sorts by a header, and the other way on a second click', () => {
    expect(nextSort('name', 'taken-desc')).toBe('name-asc')
    expect(nextSort('name', 'name-asc')).toBe('name-desc')
    expect(nextSort('date', 'taken-desc')).toBe('taken-asc')
    expect(nextSort('size', 'name-asc')).toBe('size-desc')
    expect(nextSort('camera', 'name-asc')).toBeNull()
    expect(ariaSort('date', 'taken-desc')).toBe('descending')
    expect(ariaSort('name', 'name-asc')).toBe('ascending')
    expect(ariaSort('size', 'name-asc')).toBeUndefined()
  })

  it('shows "Added by" only where several people add, and drops the least needed columns when narrow', () => {
    expect(visibleColumns(DEFAULT_PREFS, false, 1600, 720)).toEqual(['date', 'type', 'size', 'dimensions', 'length', 'camera'])
    expect(visibleColumns(DEFAULT_PREFS, true, 1600, 720)).toContain('addedBy')
    expect(visibleColumns(DEFAULT_PREFS, false, 720, 720)).toEqual(['date', 'type', 'size'])
    // Two-line rows show everything chosen.
    expect(visibleColumns(DEFAULT_PREFS, false, 360, 720)).toHaveLength(6)
    expect(gridTemplate({ ...DEFAULT_PREFS, widths: { date: 200 } }, ['date'])).toBe('44px minmax(200px, 1fr) 200px')
  })

  it('ignores stored preferences it cannot read', () => {
    localStorage.setItem('openphotos.list', '{nonsense')
    expect(readPrefs()).toEqual(DEFAULT_PREFS)
    localStorage.setItem('openphotos.list', JSON.stringify({ hidden: ['type', 'bogus'], widths: { date: 9999, bogus: 1 }, compact: true }))
    expect(readPrefs()).toEqual({ hidden: ['type'], widths: { date: 640 }, compact: true })
  })

  it('names a camera without repeating the make', () => {
    expect(cameraLabel('Nikon', 'Z 6')).toBe('Nikon Z 6')
    expect(cameraLabel('Canon', 'Canon EOS R5')).toBe('Canon EOS R5')
    expect(cameraLabel(null, 'X100V')).toBe('X100V')
    expect(cameraLabel('Sony', null)).toBe('Sony')
  })
})
