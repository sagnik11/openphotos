/**
 * Places (OP-046): the client of `/api/places` (server/README.md, "Places API"). Ids are strings, a GeoNames number or
 * the UUID of a personal place, and are what the filter field `placeIds` takes. Everything counts only the user's own
 * photos, and names and personal places are theirs alone.
 */
import { useCallback, useEffect, useState } from 'react'
import { apiRequest, getJson, isApiError, postJson } from '../api/http'
import type { LibraryStore } from '../store/types'

export type PlaceKind = 'country' | 'region' | 'city' | 'personal'
export type PlaceSort = 'count' | 'name' | 'recent'
export const PLACE_SORTS: readonly PlaceSort[] = ['count', 'name', 'recent']

export type Attribution = { text: string; url: string; license: string; licenseUrl: string }
/** `customName` is what the user calls it; show it instead of `name` (`placeName`). */
export type PlaceRef = { id: string; name: string; customName: string | null }
export type Cover = { assetId: string; thumb: string | null }

export type Place = PlaceRef & {
  kind: PlaceKind
  countryCode: string | null
  region: PlaceRef | null
  country: PlaceRef | null
  lat: number
  lon: number
  /** Personal places only. */
  radiusM: number | null
}

/** A place with photos in it. Dates are wall-clock times (`YYYY-MM-DDTHH:MM:SS`). */
export type PlaceEntry = PlaceRef & {
  kind: PlaceKind
  count: number
  firstTakenAt: string | null
  lastTakenAt: string | null
  cover: Cover | null
}
export type RegionEntry = PlaceEntry & { cities: PlaceEntry[] }
export type CountryEntry = PlaceEntry & { countryCode: string; regions: RegionEntry[]; cities: PlaceEntry[] }

export type PlacesAnswer = {
  countries: CountryEntry[]
  personal: PlaceEntry[]
  noLocation: number
  unnamed: number
  attribution: Attribution
}

export type Visit = { firstTakenAt: string; lastTakenAt: string; count: number; cover: Cover }

export type PlaceDetail = {
  place: Place
  count: number
  firstTakenAt: string | null
  lastTakenAt: string | null
  cover: Cover | null
  /** Of the photos; `west` greater than `east` crosses the antimeridian. */
  bounds: { west: number; south: number; east: number; north: number } | null
  /** Newest first, at most 100 of `visitCount`. */
  visits: Visit[]
  visitCount: number
  nearby: Array<PlaceEntry & { distanceKm: number }>
  children: PlaceEntry[]
  attribution: Attribution
}

export type PersonalPlaceInput = { name: string; lat: number; lon: number; radiusM: number }

export const MIN_RADIUS_M = 25
export const MAX_RADIUS_M = 50_000
export const DEFAULT_RADIUS_M = 200
/** The longest name the server takes. */
export const MAX_NAME = 200
/** The longest search text the server takes. */
const MAX_QUERY = 100

const one = (id: string) => `/api/places/${encodeURIComponent(id)}`
const personal = (id: string) => `/api/places/personal/${encodeURIComponent(id)}`

export const searchPlaces = (q: string, { limit = 8, signal }: { limit?: number; signal?: AbortSignal } = {}) =>
  getJson<{ results: Place[]; attribution: Attribution }>(`/api/places/search?${new URLSearchParams({ q: q.slice(0, MAX_QUERY), limit: String(limit) })}`, { signal })

export const renamePlace = (id: string, name: string) => apiRequest<Place>(`${one(id)}/name`, { method: 'PUT', json: { name } }).then((r) => r.data)
export const resetPlaceName = (id: string) => apiRequest<Place>(`${one(id)}/name`, { method: 'DELETE' }).then((r) => r.data)

export const createPersonalPlace = (input: PersonalPlaceInput) => postJson<Place>('/api/places/personal', input)
export const editPersonalPlace = (id: string, input: PersonalPlaceInput) => apiRequest<Place>(personal(id), { method: 'PATCH', json: input }).then((r) => r.data)
export const deletePersonalPlace = (id: string) => apiRequest(personal(id), { method: 'DELETE' }).then(() => undefined)

export type Loaded<T> = {
  data: T | null
  /** `error` and `missing` (404) only when there is nothing to show; a failed refresh keeps what is on screen. */
  status: 'loading' | 'ready' | 'error' | 'missing'
  /** What is shown is the last answer to another question (the list's order), and the new one is on its way. */
  stale: boolean
  reload: () => void
}

/** Changes in the library arrive in bursts (an upload, a bulk edit): one refresh for each. */
export const REFRESH_DELAY_MS = 600

/** Reads `path`, and again (quietly) when the library changes. */
function useLibraryAnswer<T>(path: string, store: LibraryStore): Loaded<T> {
  const [state, setState] = useState<{ path: string; data: T | null; status: Loaded<T>['status'] }>({ path, data: null, status: 'loading' })
  const [attempt, setAttempt] = useState(0)
  const reload = useCallback(() => setAttempt((n) => n + 1), [])

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined
    const stop = store.onStorageChange(() => {
      clearTimeout(timer)
      timer = setTimeout(reload, REFRESH_DELAY_MS)
    })
    return () => {
      stop()
      clearTimeout(timer)
    }
  }, [store, reload])

  useEffect(() => {
    const abort = new AbortController()
    // Trying again after a failure is a wait like the first one.
    setState((s) => (s.status === 'error' ? { path, data: null, status: 'loading' } : s))
    getJson<T>(path, { signal: abort.signal }).then(
      (data) => setState({ path, data, status: 'ready' }),
      (error: unknown) => {
        if (abort.signal.aborted) return
        const missing = isApiError(error) && error.status === 404
        setState((s) => (s.path === path && s.data !== null && !missing ? s : { path, data: null, status: missing ? 'missing' : 'error' }))
      },
    )
    return () => abort.abort()
  }, [path, attempt])

  // The order of a list changes in place (the old rows stay until the new ones arrive); `PlacePage` is keyed by id.
  return { data: state.data, status: state.status, stale: state.data !== null && state.path !== path, reload }
}

export const usePlaces = (sort: PlaceSort, store: LibraryStore) => useLibraryAnswer<PlacesAnswer>(`/api/places?sort=${sort}`, store)
export const usePlace = (id: string, store: LibraryStore) => useLibraryAnswer<PlaceDetail>(one(id), store)
