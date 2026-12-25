import { useLocation, useSearchParams } from 'react-router'
import { DEFAULT_SORT, parseFilters, writeFilters } from '../filters/model'

/**
 * The `?q=` part of the URL on its own, so links keep the search while dropping `open`. On a smart album's page the
 * search belongs to the album: leaving it must not search the rest of the library.
 */
export function useQuerySearch(): string {
  const [params] = useSearchParams()
  const { pathname } = useLocation()
  const q = pathname.startsWith('/albums/smart/') ? null : params.get('q')
  return q ? `?${new URLSearchParams({ q })}` : ''
}

/**
 * The search and the filters for a link to the map, so it shows the same photos. Without what means nothing there: the
 * order, the location filter and the place "No location" (the map is the photos that have one), "Added by" (it draws the user's own photos)
 * and people and tags (it does not know them).
 */
export function useMapSearch(): string {
  const [params] = useSearchParams()
  const { state } = parseFilters(params)
  const search = writeFilters(new URLSearchParams(), { ...state, places: state.places.filter((p) => p !== 'none'), location: null, uploadedBy: [], personIds: [], peopleMatch: 'any', tagIds: [], tagsMatch: 'any', sort: DEFAULT_SORT }).toString()
  return search ? `?${search}` : ''
}
