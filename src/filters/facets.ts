/**
 * Live counts for the filter bar: `POST /api/facets` (server/README.md, "Filters and facets"). Each facet's counts
 * leave that facet's own selection out and apply every other one (disjunctive faceting), so a value shows how many
 * items choosing it would give. Requests are debounced and the previous counts stay on screen while the next ones
 * are on their way, so nothing flashes.
 */
import { useCallback, useEffect, useState } from 'react'
import { postJson } from '../api/http'
import { afterFirstPictures } from '../grid/firstPictures'

export type ValueCount = { value: string; count: number }

/** A place in the counts; show `customName` (what the viewer calls it) instead of `name` when there is one. */
export type PlaceCount = { id: string; name: string; customName: string | null; count: number }
export type RegionCount = PlaceCount & { cities: PlaceCount[] }
export type CountryCount = PlaceCount & { countryCode: string; regions: RegionCount[]; cities: PlaceCount[] }
export type PlaceFacetData = {
  countries: CountryCount[]
  personal: Array<{ id: string; name: string; count: number }>
  /** Photos without a location, and with one but no named place there. */
  none: number
  unnamed: number
}

/** `name` null: a group without a name. */
export type PersonCount = { id: string; name: string | null; count: number; coverFaceId: string | null }

/** One of the user's own tags. */
export type TagCount = { id: string; name: string; count: number }

export type FacetsAnswer = {
  total: number
  syncToken?: string
  facets: {
    date: { years: Array<{ year: number; count: number; months: Array<{ month: string; count: number }> }> }
    kind: ValueCount[]
    cameraMake: ValueCount[]
    cameraModel: Array<ValueCount & { make: string }>
    lens: ValueCount[]
    /** Only ever the viewer's own photos, in a shared album too. */
    place?: PlaceFacetData
    location: { withLocation: number; withoutLocation: number }
    fileType: ValueCount[]
    orientation: ValueCount[]
    favorite: number
    album: Array<{ id: string; name: string; count: number; own: boolean }>
    uploadedBy: Array<{ id: string; name: string; count: number }>
    /** Only from a server that groups people, and never in somebody else's album. */
    people?: PersonCount[]
    /** Only from a server that has tags, and empty in somebody else's album. */
    tags?: TagCount[]
  }
}

/** Waits this long after the last change before asking (a burst of clicks makes one request). */
export const FACETS_DEBOUNCE_MS = 150

export type FacetsState = {
  data: FacetsAnswer | null
  /** A request for the current filter is on its way (the counts shown may be the previous filter's). */
  busy: boolean
  error: boolean
  /** Asks again after a failure. */
  retry: () => void
}

/**
 * The counts for a filter body, or null to ask nothing (no server, or no timeline). The body's JSON is the cache key:
 * the same filter asks once. The first pictures come first (`grid/firstPictures.ts`).
 */
export function useFacets(body: Record<string, unknown> | null, fetchFacets = defaultFetch): FacetsState {
  const key = body ? JSON.stringify(body) : null
  const [state, setState] = useState<{ key: string | null; data: FacetsAnswer | null; error: boolean }>({ key: null, data: null, error: false })

  const [attempt, setAttempt] = useState(0)
  const retry = useCallback(() => {
    setState((s) => ({ key: null, data: s.data, error: false }))
    setAttempt((n) => n + 1)
  }, [])

  useEffect(() => {
    if (key === null) return
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout> | undefined
    const ask = () => {
      fetchFacets(JSON.parse(key) as Record<string, unknown>, controller.signal).then(
        (data) => setState({ key, data, error: false }),
        () => {
          if (!controller.signal.aborted) setState((s) => ({ key, data: s.data, error: true }))
        },
      )
    }
    const cancel = afterFirstPictures(() => {
      timer = setTimeout(ask, FACETS_DEBOUNCE_MS)
    })
    return () => {
      cancel()
      clearTimeout(timer)
      controller.abort()
    }
  }, [key, fetchFacets, attempt])

  return { data: state.data, busy: key !== null && state.key !== key, error: state.key === key && state.error, retry }
}

function defaultFetch(body: Record<string, unknown>, signal: AbortSignal): Promise<FacetsAnswer> {
  return postJson<FacetsAnswer>('/api/facets', body, { signal })
}
