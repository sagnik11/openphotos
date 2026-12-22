/**
 * Which view shows the filtered set (OP-038, 04-browse-sort-filter.md sections 3.1 and 6): the timeline, the list or
 * the bento grid. `view=list` or `view=bento` in the URL (the timeline is the absence of it) always wins; the last
 * view chosen is remembered per destination type (Photos, Favorites, albums, shared albums), as the group mode is.
 */
import { useCallback, useEffect, useState } from 'react'
import { useLocation, useNavigationType, useSearchParams } from 'react-router'

export const VIEW_MODES = ['timeline', 'list', 'bento'] as const
export type ViewMode = (typeof VIEW_MODES)[number]

export const VIEW_PARAM = 'view'
const KEY = 'openphotos.view.'

export const parseViewMode = (value: string | null): ViewMode | null =>
  value !== null && (VIEW_MODES as readonly string[]).includes(value) ? (value as ViewMode) : null

export function readViewMode(destination: string): ViewMode {
  try {
    return parseViewMode(localStorage.getItem(KEY + destination)) ?? 'timeline'
  } catch {
    return 'timeline'
  }
}

export function writeViewMode(destination: string, mode: ViewMode) {
  try {
    localStorage.setItem(KEY + destination, mode)
  } catch {
    // Private mode or full storage: the choice lasts for this visit only.
  }
}

type Decided = { destination: string; locationKey: string; mode: ViewMode }

export type Arrival = {
  /** `view` in the URL, if it names one. */
  param: ViewMode | null
  /** What was on screen before this address. */
  previous: Decided | null
  destination: string
  navigation: 'POP' | 'PUSH' | 'REPLACE'
  remembered: ViewMode
}

/**
 * The view an address shows. Without `view`: on arriving at a destination, the remembered one; going Back or Forward
 * to an address without it, the timeline (that is what that entry showed); following a link or changing a filter
 * from another view, the remembered one (a switch to the timeline has already remembered it).
 */
export function decideViewMode({ param, previous, destination, navigation, remembered }: Arrival): ViewMode {
  if (param) return param
  if (!previous || previous.destination !== destination) return remembered
  if (navigation === 'POP' || previous.mode === 'timeline') return 'timeline'
  return remembered
}

export function useViewMode(destination: string): [ViewMode, (mode: ViewMode) => void] {
  const [params, setParams] = useSearchParams()
  const location = useLocation()
  const navigation = useNavigationType()
  const param = parseViewMode(params.get(VIEW_PARAM))
  const [decided, setDecided] = useState<Decided | null>(null)
  let current = decided
  if (!current || current.locationKey !== location.key || current.destination !== destination) {
    const mode = decideViewMode({ param, previous: decided, destination, navigation, remembered: readViewMode(destination) })
    current = { destination, locationKey: location.key, mode }
    setDecided(current)
  }
  const mode = current.mode

  // A remembered view is written into the address (in place), so reload, Back and a copied link show the same thing.
  const missing = param === null && mode !== 'timeline'
  useEffect(() => {
    if (!missing) return
    setParams(
      (p) => {
        const next = new URLSearchParams(p)
        next.set(VIEW_PARAM, mode)
        return next
      },
      { replace: true },
    )
  }, [missing, mode, setParams])

  const set = useCallback(
    (next: ViewMode) => {
      writeViewMode(destination, next)
      setParams((p) => {
        const out = new URLSearchParams(p)
        if (next === 'timeline') out.delete(VIEW_PARAM)
        else out.set(VIEW_PARAM, next)
        return out
      })
    },
    [destination, setParams],
  )
  return [mode, set]
}
