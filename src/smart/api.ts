/**
 * Smart albums (OP-066): a filter with a name (server/README.md, "Smart albums"). The page shows whatever the filter
 * matches now; nothing is stored about the photos.
 */
import { useCallback, useEffect, useState } from 'react'
import { apiRequest, getJson, isApiError, postJson } from '../api/http'
import { DEFAULT_SORT, EMPTY_FILTERS, previousDay, SORTS, toServerFilter, writeFilters, type FilterState, type ServerFilter, type SortKey } from '../filters/model'

/** The filter as the server keeps it: the bar's fields, the search text, and whether it is of Favorites. */
export type SavedFilter = ServerFilter & { q?: string; favorite?: boolean }

export type SmartAlbum = {
  id: string
  name: string
  filter: SavedFilter
  sort: string
  /** Albums in the filter that were deleted or are no longer shared with the user: it cannot be shown with them. */
  missingAlbums: string[]
}

type Changes = { name?: string; filter?: SavedFilter; sort?: SortKey }

const PATH = '/api/smart-albums'
const one = (id: string) => `${PATH}/${encodeURIComponent(id)}`

export const createSmartAlbum = (input: Required<Changes>) => postJson<SmartAlbum>(PATH, input)
export const updateSmartAlbum = (id: string, changes: Changes) => apiRequest<SmartAlbum>(one(id), { method: 'PATCH', json: changes }).then((r) => r.data)
export const deleteSmartAlbum = (id: string) => apiRequest(one(id), { method: 'DELETE' }).then(() => undefined)

/** The filter bar's state, to save. The order is saved next to it. */
export function toSaved(state: FilterState, favorite: boolean): SavedFilter {
  const q = state.q.trim()
  return { ...toServerFilter(state), ...(q && { q }), ...(favorite && { favorite }) }
}

/** A saved filter as the bar's state: the inverse of `toSaved`. */
export function fromSaved({ filter: f, sort }: Pick<SmartAlbum, 'filter' | 'sort'>): FilterState {
  return {
    ...EMPTY_FILTERS,
    q: f.q ?? '',
    years: f.years ?? [],
    months: f.months ?? [],
    from: f.takenFrom?.slice(0, 10) ?? null,
    to: f.takenTo ? previousDay(f.takenTo.slice(0, 10)) : null,
    onThisDay: f.onThisDay ?? null,
    kinds: f.kinds ?? [],
    makes: f.cameraMakes ?? [],
    models: f.cameraModels ?? [],
    lenses: f.lenses ?? [],
    places: f.placeIds ?? [],
    location: f.hasLocation === undefined ? null : f.hasLocation ? 'with' : 'without',
    fileTypes: f.fileTypes ?? [],
    orientations: f.orientations ?? [],
    uploadedBy: f.uploadedBy ?? [],
    albums: f.albumIds ?? [],
    personIds: f.personIds ?? [],
    peopleMatch: f.peopleMatch ?? 'any',
    tagIds: f.tagIds ?? [],
    tagsMatch: f.tagsMatch ?? 'any',
    sort: (SORTS as readonly string[]).includes(sort) ? (sort as SortKey) : DEFAULT_SORT,
  }
}

/** The filter's part of a URL, always written the same way, so two states can be compared. */
export const searchOf = (state: FilterState) =>
  writeFilters(new URLSearchParams(), {
    ...state,
    q: state.q.trim(),
    // For one person "together" means nothing, and it is not saved. Nor is "all of them" for one tag.
    peopleMatch: state.personIds.length > 1 ? state.peopleMatch : 'any',
    tagsMatch: state.tagIds.length > 1 ? state.tagsMatch : 'any',
  }).toString()

export const smartAlbumLink = (album: SmartAlbum) => ({ pathname: `/albums/smart/${encodeURIComponent(album.id)}`, search: searchOf(fromSaved(album)) })

export type SmartAlbums = {
  albums: SmartAlbum[]
  status: 'loading' | 'ready' | 'failed'
  reload: () => void
  /** Puts what a change answered in the list, without asking again. */
  replace: (album: SmartAlbum) => void
}

export function useSmartAlbums(): SmartAlbums {
  const [state, setState] = useState<Pick<SmartAlbums, 'albums' | 'status'>>({ albums: [], status: 'loading' })
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    const abort = new AbortController()
    getJson<SmartAlbum[]>(PATH, { signal: abort.signal }).then(
      (albums) => setState({ albums, status: 'ready' }),
      (error: unknown) => {
        if (abort.signal.aborted) return
        // 404: a server from before smart albums has none.
        setState({ albums: [], status: isApiError(error) && error.status === 404 ? 'ready' : 'failed' })
      },
    )
    return () => abort.abort()
  }, [attempt])
  const reload = useCallback(() => {
    setState({ albums: [], status: 'loading' })
    setAttempt((n) => n + 1)
  }, [])
  const replace = useCallback((album: SmartAlbum) => setState((s) => ({ ...s, albums: s.albums.map((a) => (a.id === album.id ? album : a)) })), [])
  return { ...state, reload, replace }
}
