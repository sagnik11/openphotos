import type { Page, Route } from '@playwright/test'
import type { Mock, Row } from './libraryMock'

// The places side of the mocked server (OP-046; server/README.md "Places API"): a small gazetteer, names of the
// user's own, personal places, and what the filter and the facets need. A row's place is `placeId` (a city, region or
// country below); `hasLocation` without one is "no place name". Register `mockPlaces` after `mockLibrary`.

type Point = { lat: number; lon: number }
type GazetteerPlace = Point & { id: string; kind: 'country' | 'region' | 'city'; name: string; code: string; parent: string | null }

export const INDIA = '1269750'
export const GOA = '1271157'
export const PALOLEM = '1260341'
export const PANAJI = '1260607'
export const KERALA = '1267254'
export const FRANCE = '3017382'
export const ILE_DE_FRANCE = '3012874'
export const PARIS = '2988507'
export const MONACO = '2993457'

const GAZETTEER: GazetteerPlace[] = [
  { id: INDIA, kind: 'country', name: 'India', code: 'IN', parent: null, lat: 22, lon: 79 },
  { id: GOA, kind: 'region', name: 'Goa', code: 'IN', parent: INDIA, lat: 15.33, lon: 74.08 },
  { id: PALOLEM, kind: 'city', name: 'Palolem', code: 'IN', parent: GOA, lat: 15.01, lon: 74.0232 },
  { id: PANAJI, kind: 'city', name: 'Panaji', code: 'IN', parent: GOA, lat: 15.4989, lon: 73.8278 },
  { id: KERALA, kind: 'region', name: 'Kerala', code: 'IN', parent: INDIA, lat: 10.5, lon: 76.5 },
  { id: FRANCE, kind: 'country', name: 'France', code: 'FR', parent: null, lat: 46, lon: 2 },
  { id: ILE_DE_FRANCE, kind: 'region', name: 'Île-de-France', code: 'FR', parent: FRANCE, lat: 48.5, lon: 2.5 },
  { id: PARIS, kind: 'city', name: 'Paris', code: 'FR', parent: ILE_DE_FRANCE, lat: 48.8534, lon: 2.3488 },
  { id: MONACO, kind: 'country', name: 'Monaco', code: 'MC', parent: null, lat: 43.7333, lon: 7.4 },
]
const byId = new Map(GAZETTEER.map((p) => [p.id, p]))

/** The place of a row and what contains it, smallest first. */
function pathOf(r: Row): GazetteerPlace[] {
  const out: GazetteerPlace[] = []
  for (let p = byId.get(String(r.placeId)); p; p = byId.get(p.parent ?? '')) out.push(p)
  return out
}
const personalOf = (r: Row) => (r.personalPlaces ?? []) as Array<{ id: string; name: string }>

export const inPlaces = (r: Row, ids: string[]): boolean =>
  ids.some((id) =>
    id === 'none' ? !r.hasLocation : id === 'unnamed' ? !!r.hasLocation && pathOf(r).length === 0 : pathOf(r).some((p) => p.id === id) || personalOf(r).some((p) => p.id === id),
  )

type Entry = { id: string; name: string; customName: string | null; count: number }

/** The Place facet's tree over the rows, most photos first. */
export function placeFacet(rows: Row[]) {
  const count = (p: GazetteerPlace) => rows.filter((r) => pathOf(r).includes(p)).length
  const level = (kind: string, parent: string | null): Array<Entry & { countryCode: string }> =>
    GAZETTEER.filter((p) => p.kind === kind && p.parent === parent)
      .map((p) => ({ id: p.id, name: p.name, customName: null, countryCode: p.code, count: count(p) }))
      .filter((p) => p.count > 0)
      .sort((a, b) => b.count - a.count)
  const personal = new Map<string, { id: string; name: string; count: number }>()
  for (const r of rows) for (const p of personalOf(r)) personal.set(p.id, { ...p, count: (personal.get(p.id)?.count ?? 0) + 1 })
  return {
    countries: level('country', null).map((c) => ({
      ...c,
      regions: level('region', c.id).map((r) => ({ ...r, cities: level('city', r.id) })),
      cities: level('city', c.id),
    })),
    personal: [...personal.values()],
    none: rows.filter((r) => inPlaces(r, ['none'])).length,
    unnamed: rows.filter((r) => inPlaces(r, ['unnamed'])).length,
  }
}

const attribution = {
  text: 'Place names from GeoNames',
  url: 'https://www.geonames.org/',
  license: 'CC-BY-4.0',
  licenseUrl: 'https://creativecommons.org/licenses/by/4.0/',
}

function metres(a: Point, b: Point): number {
  const rad = Math.PI / 180
  const h = Math.sin(((b.lat - a.lat) * rad) / 2) ** 2 + Math.cos(a.lat * rad) * Math.cos(b.lat * rad) * Math.sin(((b.lon - a.lon) * rad) / 2) ** 2
  return 2 * 6_371_009 * Math.asin(Math.sqrt(h))
}

type Personal = Point & { id: string; name: string; radiusM: number }
export type PlacesMock = {
  names: Map<string, string>
  personal: Personal[]
  /** Search texts, in order. */
  searches: string[]
  /** `POST` and `PATCH` bodies of personal places. */
  saved: unknown[]
  /** Location edits (OP-047), in order: the ids and the edit. */
  located: Array<{ ids: string[]; edit: LocationEdit }>
}

type LocationEdit = { mode: 'set' | 'remove' | 'reset'; lat?: number; lon?: number }

/** The photos taken in or around a place, as a row and its position. */
export const located = (placeId: string | null, over: Partial<Row> = {}): Partial<Row> => {
  const p = byId.get(placeId ?? '')
  return { hasLocation: true, location: p ? { lat: p.lat, lon: p.lon } : { lat: -30, lon: -20 }, ...(p && { placeId }), ...over }
}

export async function mockPlaces(page: Page, m: Mock): Promise<PlacesMock> {
  const mock: PlacesMock = { names: new Map(), personal: [], searches: [], saved: [], located: [] }
  const json = (route: Route, status: number, body: unknown) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) }).catch(() => {})
  const missing = (route: Route) => json(route, 404, { detail: { code: 'not_found', message: 'Not found.' } })

  const ref = (id: string | null) => {
    const p = byId.get(id ?? '')
    return p ? { id: p.id, name: p.name, customName: mock.names.get(p.id) ?? null } : null
  }
  const placeOut = (p: GazetteerPlace) => {
    const parent = byId.get(p.parent ?? '')
    return {
      ...ref(p.id)!,
      kind: p.kind,
      countryCode: p.code,
      region: parent?.kind === 'region' ? ref(parent.id) : null,
      country: p.kind === 'country' ? null : ref(parent?.kind === 'country' ? parent.id : (parent?.parent ?? null)),
      lat: p.lat,
      lon: p.lon,
      radiusM: null,
    }
  }
  const personalOut = (p: Personal) => ({ ...p, kind: 'personal', customName: null, countryCode: null, region: null, country: null })

  /** Which photos are in the personal places, and what the info panel says of each photo. */
  const refresh = () => {
    for (const r of m.rows) {
      const at = r.location as Point | null | undefined
      r.personalPlaces = at ? mock.personal.filter((p) => metres(p, at) <= p.radiusM).map(({ id, name }) => ({ id, name })) : []
      const city = pathOf(r)[0]
      m.details.set(r.id, {
        metadata: at ? { latitude: at.lat, longitude: at.lon } : null,
        ...m.details.get(r.id),
        place: city ? placeOut(city) : null,
        personalPlaces: r.personalPlaces,
      })
    }
  }
  refresh()

  const stats = (rows: Row[]) => {
    const sorted = [...rows].sort((a, b) => (a.sortKey < b.sortKey ? 1 : -1))
    const cover = sorted[0]
    return {
      count: rows.length,
      firstTakenAt: sorted.at(-1)?.sortKey.slice(0, 19) ?? null,
      lastTakenAt: cover?.sortKey.slice(0, 19) ?? null,
      cover: cover ? { assetId: cover.id, thumb: (cover.variants as Record<string, string>).thumb ?? null } : null,
    }
  }
  const rowsIn = (id: string) => m.rows.filter((r) => inPlaces(r, [id]))
  const entry = (p: GazetteerPlace) => ({ ...ref(p.id)!, kind: p.kind, countryCode: p.code, ...stats(rowsIn(p.id)) })
  const personalEntry = (p: Personal) => ({ id: p.id, name: p.name, customName: null, kind: 'personal', ...stats(rowsIn(p.id)) })

  // --- Setting locations (server/README.md, "Setting locations") ---
  /** What the file of each edited photo says. */
  const inFile = new Map<string, { location: unknown; placeId: unknown }>()
  const near = (at: Point) => GAZETTEER.filter((p) => p.kind === 'city').sort((a, b) => metres(a, at) - metres(b, at)).find((p) => metres(p, at) < 50_000)
  /** Edits a row as the server would; whether anything changed. */
  const relocate = (r: Row, edit: LocationEdit): boolean => {
    if (edit.mode === 'reset' ? !inFile.has(r.id) : edit.mode === 'remove' && !r.location) return false
    const original = inFile.get(r.id) ?? { location: r.location ?? null, placeId: r.placeId ?? null }
    const at = edit.mode === 'set' ? { lat: edit.lat!, lon: edit.lon! } : null
    if (edit.mode === 'reset' || (edit.mode === 'remove' && !original.location)) inFile.delete(r.id)
    else inFile.set(r.id, original)
    const next = edit.mode === 'reset' ? original : { location: at, placeId: at ? (near(at)?.id ?? null) : null }
    Object.assign(r, next, { hasLocation: !!next.location, rev: (r.rev as number) + 1 })
    const spot = next.location as Point | null
    m.details.set(r.id, {
      ...m.details.get(r.id),
      metadata: spot ? { latitude: spot.lat, longitude: spot.lon } : null,
      locationEdit: inFile.has(r.id) ? { original: inFile.get(r.id)!.location } : null,
    })
    m.changed.set(r.id, ++m.seq)
    refresh()
    return true
  }
  const spotOf = (r: Row) => {
    const city = pathOf(r)[0]
    return { ...(r.location as Point), place: city ? placeOut(city) : null, personalPlaces: r.personalPlaces, assetId: r.id }
  }
  const timeOf = (r: Row) => Date.parse(`${r.sortKey.slice(0, 19)}Z`)

  await page.route('**/api/assets/*/location', async (route) => {
    const request = route.request()
    const id = new URL(request.url()).pathname.split('/')[3]
    const r = m.rows.find((x) => x.id === id)
    if (request.method() !== 'PATCH' || !r) return missing(route)
    const edit = request.postDataJSON() as LocationEdit
    const match = request.headers()['if-match']
    if (match && match.replaceAll('"', '') !== String(r.rev)) return json(route, 412, { detail: { code: 'conflict', message: 'Changed.', asset: r } })
    mock.located.push({ ids: [r.id], edit })
    relocate(r, edit)
    return json(route, 200, r)
  })
  await page.route(/\/api\/assets\/location(\/suggestions|\/days)?$/, async (route) => {
    const { assetIds = [], days = [], ...edit } = route.request().postDataJSON() as LocationEdit & { assetIds?: string[]; days?: string[] }
    const kind = new URL(route.request().url()).pathname.split('/')[4]
    const withSpot = m.rows.filter((r) => r.location)
    if (kind === 'days') {
      const found = days.flatMap((day) => {
        const there = withSpot.filter((r) => r.sortKey.startsWith(day))
        const first = there[0]
        if (!first || there.some((r) => metres(r.location as Point, first.location as Point) > 50_000)) return []
        return [{ ...spotOf(first), day, count: there.length }]
      })
      return json(route, 200, { days: found, attribution })
    }
    if (kind === 'suggestions') {
      const targets = m.rows.filter((r) => assetIds.includes(r.id))
      const best = new Map<unknown, { r: Row; seconds: number }>()
      for (const r of withSpot)
        for (const target of targets) {
          const seconds = (timeOf(r) - timeOf(target)) / 1000
          if (r === target || Math.abs(seconds) > 7200) continue
          const known = best.get(r.placeId)
          if (!known || Math.abs(seconds) < Math.abs(known.seconds)) best.set(r.placeId, { r, seconds })
        }
      const closest = [...best.values()].sort((a, b) => Math.abs(a.seconds) - Math.abs(b.seconds)).slice(0, 3)
      return json(route, 200, { suggestions: closest.map(({ r, seconds }) => ({ ...spotOf(r), seconds })), attribution })
    }
    mock.located.push({ ids: assetIds, edit })
    const own = m.rows.filter((r) => assetIds.includes(r.id))
    const count = own.filter((r) => relocate(r, edit)).length
    const skipped = assetIds.filter((id) => !own.some((r) => r.id === id)).map((id) => ({ id, reason: 'not_found' }))
    return json(route, 200, { count, skipped, syncToken: String(m.seq) })
  })

  await page.route('**/api/places**', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const method = request.method()
    const body = method === 'POST' || method === 'PUT' || method === 'PATCH' ? (request.postDataJSON() as Record<string, unknown>) : {}
    const parts = url.pathname.split('/').slice(3).map(decodeURIComponent)

    if (parts.length === 0) {
      const sort = url.searchParams.get('sort') ?? 'count'
      const ordered = <T extends ReturnType<typeof entry> | ReturnType<typeof personalEntry>>(list: T[]) =>
        list.sort((a, b) =>
          sort === 'name' ? (a.customName ?? a.name).localeCompare(b.customName ?? b.name) : sort === 'recent' ? ((a.lastTakenAt ?? '') < (b.lastTakenAt ?? '') ? 1 : -1) : b.count - a.count,
        )
      const level = (kind: string, parent: string | null) => ordered(GAZETTEER.filter((p) => p.kind === kind && p.parent === parent).map(entry).filter((p) => p.count > 0))
      return json(route, 200, {
        countries: level('country', null).map((c) => ({ ...c, regions: level('region', c.id).map((r) => ({ ...r, cities: level('city', r.id) })), cities: level('city', c.id) })),
        personal: ordered(mock.personal.map(personalEntry)),
        noLocation: rowsIn('none').length,
        unnamed: rowsIn('unnamed').length,
        attribution,
        syncToken: String(m.seq),
      })
    }
    if (parts[0] === 'search') {
      const q = url.searchParams.get('q')!.toLowerCase()
      mock.searches.push(q)
      const results = [...mock.personal.filter((p) => p.name.toLowerCase().includes(q)).map(personalOut), ...GAZETTEER.filter((p) => p.name.toLowerCase().startsWith(q)).map(placeOut)]
      return json(route, 200, { results, attribution })
    }
    if (parts[0] === 'personal') {
      if (method === 'POST') {
        mock.saved.push(body)
        const p = { ...(body as Omit<Personal, 'id'>), id: `00000000-0000-4000-b000-${String(mock.personal.length + 1).padStart(12, '0')}` }
        mock.personal.push(p)
        refresh()
        return json(route, 201, personalOut(p))
      }
      const p = mock.personal.find((x) => x.id === parts[1])
      if (!p) return missing(route)
      if (method === 'PATCH') {
        mock.saved.push(body)
        Object.assign(p, body)
      } else mock.personal = mock.personal.filter((x) => x !== p)
      refresh()
      return method === 'PATCH' ? json(route, 200, personalOut(p)) : route.fulfill({ status: 204 }).catch(() => {})
    }

    const known = byId.get(parts[0]!)
    if (parts[1] === 'name') {
      if (!known) return missing(route)
      if (method === 'PUT') mock.names.set(known.id, String(body.name))
      else mock.names.delete(known.id)
      refresh()
      return json(route, 200, placeOut(known))
    }
    const own = mock.personal.find((p) => p.id === parts[0])
    if (!known && !own) return missing(route)
    const at: Point = known ?? own!
    const rows = rowsIn(parts[0]!).sort((a, b) => (a.sortKey < b.sortKey ? 1 : -1))
    // A gap of more than two days starts another visit.
    const visits: Row[][] = []
    for (const r of rows) {
      const last = visits.at(-1)?.at(-1)
      if (last && Date.parse(last.sortKey.slice(0, 10)) - Date.parse(r.sortKey.slice(0, 10)) <= 2 * 86_400_000) visits.at(-1)!.push(r)
      else visits.push([r])
    }
    const points = rows.map((r) => r.location as Point)
    const children = known ? GAZETTEER.filter((p) => p.parent === known.id).map(entry).filter((p) => p.count > 0) : []
    const nearby =
      known && known.kind !== 'city'
        ? []
        : GAZETTEER.filter((p) => p.kind === 'city' && p !== known)
            .map((p) => ({ ...entry(p), distanceKm: Math.round(metres(at, p) / 100) / 10 }))
            .filter((p) => p.count > 0 && p.distanceKm <= 100)
    return json(route, 200, {
      place: known ? placeOut(known) : personalOut(own!),
      ...stats(rows),
      bounds: points.length
        ? { west: Math.min(...points.map((p) => p.lon)), east: Math.max(...points.map((p) => p.lon)), south: Math.min(...points.map((p) => p.lat)), north: Math.max(...points.map((p) => p.lat)) }
        : null,
      visits: visits.map(stats),
      visitCount: visits.length,
      nearby,
      children,
      attribution,
    })
  })
  return mock
}
