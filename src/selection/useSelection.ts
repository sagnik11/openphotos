import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useShortcuts } from '../keys/useShortcuts'
import { rangeIds } from './selection'

/** "Select all" asks first above this many (04 section 9). */
export const CONFIRM_ALL_ABOVE = 1000

type State = { scope: string; ids: ReadonlySet<string>; anchor: string | null }

export type Selection = {
  /** Selected ids that are in the list, in list order. */
  ids: string[]
  count: number
  /** Selected ids that are not in the list now (a filter hides them); they come back when the filter does. */
  hidden: number
  has: (id: string) => boolean
  /** Selects or deselects one photo; it becomes the anchor for a range. */
  toggle: (id: string) => void
  /** Selects one photo (a long press), keeping the rest. */
  add: (id: string) => void
  /** Shift-click and Shift+arrows: selects every photo from the anchor to `id`, keeping the rest. */
  extendTo: (id: string, from?: string | null) => void
  /** Ctrl/Cmd+A: every photo in the list (on the timeline, the whole index, loaded or not). */
  selectAll: () => void
  /** How many "Select all" is waiting to be confirmed for, when it is many. */
  pendingAll: number | null
  confirmAll: () => void
  cancelAll: () => void
  /** Selects or deselects many at once ("Select day"). */
  setMany: (ids: readonly string[], selected: boolean) => void
  clear: () => void
}

/** The list in order: an array, or a function that makes it on demand (the timeline's 100 000 ids). */
export type SelectionOrder = readonly string[] | (() => readonly string[])

const resolve = (order: SelectionOrder): readonly string[] => (typeof order === 'function' ? order() : order)

const EMPTY: ReadonlySet<string> = new Set()

/**
 * The grid's selection, by id. `order` is the list as loaded (the photos the grid holds, whether or not their rows
 * are in the DOM); a selected id that leaves the list (trashed, removed from the album) stops counting. A new
 * `scope` (another view, album or search) starts empty. A function as `order` is only called while something is
 * selected (and for a range or Select all).
 */
export function useSelection(order: SelectionOrder, scope: string): Selection {
  const [state, setState] = useState<State>({ scope, ids: EMPTY, anchor: null })
  const current = state.scope === scope ? state : { scope, ids: EMPTY, anchor: null }
  const orderRef = useRef(order)
  useEffect(() => {
    orderRef.current = order
  })

  const update = useCallback(
    (change: (s: State) => State) => setState((s) => change(s.scope === scope ? s : { scope, ids: EMPTY, anchor: null })),
    [scope],
  )

  const [asking, setAsking] = useState<{ scope: string; count: number } | null>(null)
  const pendingAll = asking?.scope === scope ? asking.count : null

  const ids = useMemo(() => (current.ids.size ? resolve(order).filter((id) => current.ids.has(id)) : []), [order, current.ids])

  return useMemo<Selection>(
    () => ({
      ids,
      count: ids.length,
      hidden: current.ids.size - ids.length,
      has: (id) => current.ids.has(id),
      toggle: (id) =>
        update((s) => {
          const next = new Set(s.ids)
          if (next.has(id)) next.delete(id)
          else next.add(id)
          return { ...s, ids: next, anchor: id }
        }),
      add: (id) => update((s) => ({ ...s, ids: new Set(s.ids).add(id), anchor: id })),
      extendTo: (id, from = null) =>
        update((s) => {
          const next = new Set(s.ids)
          const anchor = s.anchor ?? from ?? id
          for (const x of rangeIds(resolve(orderRef.current), anchor, id)) next.add(x)
          return { ...s, ids: next, anchor }
        }),
      selectAll: () => {
        const all = resolve(orderRef.current)
        if (all.length > CONFIRM_ALL_ABOVE) setAsking({ scope, count: all.length })
        else update((s) => ({ ...s, ids: new Set(all) }))
      },
      pendingAll,
      confirmAll: () => {
        setAsking(null)
        update((s) => ({ ...s, ids: new Set(resolve(orderRef.current)) }))
      },
      cancelAll: () => setAsking(null),
      setMany: (many, selected) =>
        update((s) => {
          const next = new Set(s.ids)
          for (const x of many) {
            if (selected) next.add(x)
            else next.delete(x)
          }
          return { ...s, ids: next, anchor: many[0] ?? s.anchor }
        }),
      clear: () => update((s) => ({ ...s, ids: EMPTY, anchor: null })),
    }),
    [ids, current.ids, update, pendingAll, scope],
  )
}

/**
 * Ctrl/Cmd+A selects every photo and Escape clears the selection, wherever focus is on the page, except in a text
 * field or inside a dialog (the viewer and the album dialogs have their own Escape).
 */
export function useSelectionShortcuts(selection: Selection, enabled: boolean) {
  useShortcuts(
    {
      selectAll: () => selection.selectAll(),
      clearSelection: () => {
        if (selection.count + selection.hidden === 0) return false
        selection.clear()
      },
    },
    enabled,
  )
}
