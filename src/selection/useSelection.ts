import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { isTextEntry, rangeIds } from './selection'

type State = { scope: string; ids: ReadonlySet<string>; anchor: string | null }

export type Selection = {
  /** Selected ids that are in the list, in list order. */
  ids: string[]
  count: number
  has: (id: string) => boolean
  /** Selects or deselects one photo; it becomes the anchor for a range. */
  toggle: (id: string) => void
  /** Selects one photo (a long press), keeping the rest. */
  add: (id: string) => void
  /** Shift-click and Shift+arrows: selects every photo from the anchor to `id`, keeping the rest. */
  extendTo: (id: string) => void
  /** Ctrl/Cmd+A: every photo loaded so far. */
  selectAll: () => void
  clear: () => void
}

const EMPTY: ReadonlySet<string> = new Set()

/**
 * The grid's selection, by id. `order` is the list as loaded (the photos the grid holds, whether or not their rows
 * are in the DOM); a selected id that leaves the list (trashed, removed from the album) stops counting. A new
 * `scope` (another view, album or search) starts empty.
 */
export function useSelection(order: readonly string[], scope: string): Selection {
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

  const ids = useMemo(() => (current.ids.size ? order.filter((id) => current.ids.has(id)) : []), [order, current.ids])

  return useMemo<Selection>(
    () => ({
      ids,
      count: ids.length,
      has: (id) => current.ids.has(id),
      toggle: (id) =>
        update((s) => {
          const next = new Set(s.ids)
          if (next.has(id)) next.delete(id)
          else next.add(id)
          return { ...s, ids: next, anchor: id }
        }),
      add: (id) => update((s) => ({ ...s, ids: new Set(s.ids).add(id), anchor: id })),
      extendTo: (id) =>
        update((s) => {
          const next = new Set(s.ids)
          for (const x of rangeIds(orderRef.current, s.anchor, id)) next.add(x)
          return { ...s, ids: next, anchor: s.anchor ?? id }
        }),
      selectAll: () => update((s) => ({ ...s, ids: new Set(orderRef.current) })),
      clear: () => update((s) => ({ ...s, ids: EMPTY, anchor: null })),
    }),
    [ids, current.ids, update],
  )
}

/**
 * Ctrl/Cmd+A selects every loaded photo and Escape clears the selection, wherever focus is on the page, except in a
 * text field or inside a dialog (the viewer and the album dialogs have their own Escape).
 */
export function useSelectionShortcuts(selection: Selection, enabled: boolean) {
  const latest = useRef(selection)
  useEffect(() => {
    latest.current = selection
  })
  useEffect(() => {
    if (!enabled) return
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.defaultPrevented || isTextEntry(e.target)) return
      if (e.target instanceof Element && e.target.closest('dialog')) return
      const s = latest.current
      if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === 'a') {
        e.preventDefault()
        s.selectAll()
      } else if (e.key === 'Escape' && s.count > 0) {
        e.preventDefault()
        s.clear()
      }
    }
    document.addEventListener('keydown', onKeyDown)
    return () => document.removeEventListener('keydown', onKeyDown)
  }, [enabled])
}
