import { useCallback, useMemo } from 'react'
import { useSearchParams } from 'react-router'
import { parseFilters, writeFilters, type FilterState } from './model'

/**
 * The filter bar's state in the URL query (04-browse-sort-filter.md section 6): reload, back and forward restore it
 * and a link carries it. A change is a new history entry (typing in the search box replaces instead, see `Shell`).
 * Other parameters (`open`) are kept.
 */
export function useFilters() {
  const [params, setParams] = useSearchParams()
  const search = params.toString()
  const parsed = useMemo(() => parseFilters(new URLSearchParams(search)), [search])

  const set = useCallback(
    (next: FilterState | ((state: FilterState) => FilterState), options: { replace?: boolean } = {}) =>
      setParams((p) => writeFilters(p, typeof next === 'function' ? next(parseFilters(p).state) : next), { replace: options.replace }),
    [setParams],
  )

  return { state: parsed.state, invalid: parsed.invalid, search, set }
}
