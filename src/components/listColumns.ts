/**
 * The list view's columns (OP-038, 04-browse-sort-filter.md section 3.3): which exist, which header sorts by what,
 * how wide they are, and the choices remembered in this browser (hidden columns, widths, compact rows).
 */
import { useCallback, useState } from 'react'
import type { SortKey } from '../filters/model'

export type DataColumn = 'date' | 'type' | 'size' | 'dimensions' | 'length' | 'camera' | 'uploaded' | 'addedBy'
export type ColumnKey = 'select' | 'name' | DataColumn

/** In reading order. */
export const DATA_COLUMNS: readonly DataColumn[] = ['date', 'type', 'size', 'dimensions', 'length', 'camera', 'uploaded', 'addedBy']

/** What a header sorts by: the order of the first click, then the reverse. Others are not sortable. */
export const COLUMN_SORT: Partial<Record<ColumnKey, readonly [SortKey, SortKey]>> = {
  name: ['name-asc', 'name-desc'],
  date: ['taken-desc', 'taken-asc'],
  size: ['size-desc', 'size-asc'],
  uploaded: ['uploaded-desc', 'uploaded-asc'],
}

export function nextSort(column: ColumnKey, sort: SortKey): SortKey | null {
  const pair = COLUMN_SORT[column]
  if (!pair) return null
  return sort === pair[0] ? pair[1] : pair[0]
}

export const ariaSort = (column: ColumnKey, sort: SortKey): 'ascending' | 'descending' | undefined =>
  COLUMN_SORT[column]?.includes(sort) ? (sort.endsWith('-asc') ? 'ascending' : 'descending') : undefined

/** "Nikon Z 6" from make and model, without saying the make twice. */
export function cameraLabel(make: string | null | undefined, model: string | null | undefined): string {
  if (!model) return make ?? ''
  if (!make || model.toLowerCase().startsWith(make.split(' ')[0]!.toLowerCase())) return model
  return `${make} ${model}`
}

export const SELECT_WIDTH = 44
export const MIN_WIDTH = 56
export const MAX_WIDTH = 640
export const RESIZE_STEP = 16
const WIDTHS: Record<'name' | DataColumn, number> = {
  name: 200,
  date: 168,
  type: 88,
  size: 80,
  dimensions: 104,
  length: 64,
  camera: 152,
  uploaded: 176,
  addedBy: 128,
}
/** When the columns do not fit, the last of these go first. */
const KEEP: readonly DataColumn[] = ['date', 'size', 'uploaded', 'type', 'camera', 'addedBy', 'dimensions', 'length']

export type ListPrefs = {
  hidden: DataColumn[]
  widths: Partial<Record<'name' | DataColumn, number>>
  compact: boolean
}

export const DEFAULT_PREFS: ListPrefs = { hidden: ['uploaded'], widths: {}, compact: false }
const KEY = 'openphotos.list'

export const widthOf = (prefs: ListPrefs, column: 'name' | DataColumn): number => prefs.widths[column] ?? WIDTHS[column]

export const clampWidth = (width: number) => Math.round(Math.min(MAX_WIDTH, Math.max(MIN_WIDTH, width)))

export function readPrefs(): ListPrefs {
  try {
    const value = JSON.parse(localStorage.getItem(KEY) ?? 'null') as Partial<ListPrefs> | null
    if (!value) return DEFAULT_PREFS
    const widths: ListPrefs['widths'] = {}
    for (const [column, width] of Object.entries(value.widths ?? {})) {
      if (column in WIDTHS && typeof width === 'number' && Number.isFinite(width)) widths[column as DataColumn] = clampWidth(width)
    }
    return {
      hidden: Array.isArray(value.hidden) ? DATA_COLUMNS.filter((c) => value.hidden!.includes(c)) : DEFAULT_PREFS.hidden,
      widths,
      compact: value.compact === true,
    }
  } catch {
    return DEFAULT_PREFS
  }
}

/**
 * The columns to show: those not hidden ("Added by" only where several people add photos). Where they would not fit
 * in `width`, the least needed go; below `fitFrom` the rows have two lines and everything chosen is on the second.
 */
export function visibleColumns(prefs: ListPrefs, shared: boolean, width: number, fitFrom: number): DataColumn[] {
  const chosen = DATA_COLUMNS.filter((c) => !prefs.hidden.includes(c) && (c !== 'addedBy' || shared))
  if (width < fitFrom) return chosen
  let room = width - SELECT_WIDTH - widthOf(prefs, 'name')
  const fitting = new Set<DataColumn>()
  for (const column of KEEP) {
    if (!chosen.includes(column)) continue
    const need = widthOf(prefs, column)
    if (need > room) break
    room -= need
    fitting.add(column)
  }
  return chosen.filter((c) => fitting.has(c))
}

export const gridTemplate = (prefs: ListPrefs, columns: readonly DataColumn[]) =>
  [`${SELECT_WIDTH}px`, `minmax(${widthOf(prefs, 'name')}px, 1fr)`, ...columns.map((c) => `${widthOf(prefs, c)}px`)].join(' ')

export function useListPrefs(): [ListPrefs, (change: (prefs: ListPrefs) => ListPrefs) => void] {
  const [prefs, setPrefs] = useState(readPrefs)
  const update = useCallback(
    (change: (prefs: ListPrefs) => ListPrefs) =>
      setPrefs((old) => {
        const next = change(old)
        try {
          localStorage.setItem(KEY, JSON.stringify(next))
        } catch {
          // Private mode or full storage: the choice lasts for this visit only.
        }
        return next
      }),
    [],
  )
  return [prefs, update]
}
