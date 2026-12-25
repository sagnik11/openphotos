/**
 * The filter bar's state (OP-037, 04-browse-sort-filter.md sections 4 to 6): what is filtered and how it is sorted,
 * read from and written to the URL query, and turned into the shared filter body of `POST /api/timeline/index` and
 * `POST /api/facets` (server/README.md, "Filters and facets").
 *
 * URL parameters. Closed vocabularies (years, months, kinds, orientations) are comma-separated, as in section 6;
 * values that are free text (camera makes and models, lenses, file types, uploaders) repeat the parameter instead, so
 * a camera name may contain a comma. Unknown parameters are left alone; invalid values are dropped and reported, so
 * the page can say "Some filters in this link were not recognized".
 *
 * | Param | Meaning | Example |
 * |---|---|---|
 * | `q` | File-name search | `q=beach` |
 * | `y` | Years | `y=2023,2024` |
 * | `m` | Months | `m=2024-06,2024-07` |
 * | `from`, `to` | Inclusive capture dates | `from=2024-06-01&to=2024-08-31` |
 * | `otd` | On this day, `MM-DD` in any year | `otd=12-20` |
 * | `type` | `photo`, `video`, `raw`, `screenshot` | `type=video,raw` |
 * | `make`, `cam`, `lens` | Camera make, model, lens (repeated; `lens=` alone is "no lens recorded") | `cam=EOS%20R5` |
 * | `place` | Place ids (GeoNames numbers or personal places' UUIDs), `none` or `unnamed` | `place=1271157,none` |
 * | `loc` | `yes` (has a location) or `no` | `loc=no` |
 * | `ft` | File types as MIME types (repeated) | `ft=image/heic` |
 * | `orient` | `landscape`, `portrait`, `square`, `panorama` | `orient=portrait` |
 * | `person` | People's ids | `person=018f…` |
 * | `pm` | `all`: the chosen people together; omitted for any of them | `pm=all` |
 * | `tag` | Ids of the user's own tags | `tag=018f…` |
 * | `tm` | `all`: photos with every chosen tag; omitted for any of them | `tm=all` |
 * | `album` | Album ids | `album=018f…` |
 * | `by` | Uploader ids in a shared album (repeated) | `by=018f…` |
 * | `sort` | A sort key; omitted for `taken-desc` | `sort=size-desc` |
 */

export const SORTS = ['taken-desc', 'taken-asc', 'uploaded-desc', 'uploaded-asc', 'name-asc', 'name-desc', 'size-desc', 'size-asc'] as const
/** `album` is the manual order of an album (OP-041): offered on album pages only, so it is not in `SORTS`. */
export type SortKey = (typeof SORTS)[number] | 'album'
export const DEFAULT_SORT: SortKey = 'taken-desc'

export const KINDS = ['photo', 'video', 'raw', 'screenshot'] as const
export type Kind = (typeof KINDS)[number]

export const ORIENTATIONS = ['landscape', 'portrait', 'square', 'panorama'] as const
export type Orientation = (typeof ORIENTATIONS)[number]

export type PeopleMatch = 'any' | 'all'
export type TagsMatch = 'any' | 'all'

export type FilterState = {
  q: string
  years: number[]
  /** `YYYY-MM`. */
  months: string[]
  /** Inclusive local dates, `YYYY-MM-DD`. */
  from: string | null
  to: string | null
  /** `MM-DD`. */
  onThisDay: string | null
  kinds: Kind[]
  makes: string[]
  models: string[]
  /** `''` is a camera with no lens recorded. */
  lenses: string[]
  /** Ids of `GET /api/places`, plus `none` (no location) and `unnamed` (a location without a named place). */
  places: string[]
  location: 'with' | 'without' | null
  fileTypes: string[]
  orientations: Orientation[]
  uploadedBy: string[]
  albums: string[]
  personIds: string[]
  /** Photos with any of the people, or with all of them together. */
  peopleMatch: PeopleMatch
  tagIds: string[]
  /** Photos with any of the tags, or with every one of them. */
  tagsMatch: TagsMatch
  sort: SortKey
}

export const EMPTY_FILTERS: FilterState = {
  q: '',
  years: [],
  months: [],
  from: null,
  to: null,
  onThisDay: null,
  kinds: [],
  makes: [],
  models: [],
  lenses: [],
  places: [],
  location: null,
  fileTypes: [],
  orientations: [],
  uploadedBy: [],
  albums: [],
  personIds: [],
  peopleMatch: 'any',
  tagIds: [],
  tagsMatch: 'any',
  sort: DEFAULT_SORT,
}

/** The URL parameters this model owns (everything else in the query, such as `open`, is kept as it is). */
export const FILTER_PARAMS = ['q', 'y', 'm', 'from', 'to', 'otd', 'type', 'make', 'cam', 'lens', 'place', 'loc', 'ft', 'orient', 'by', 'album', 'person', 'pm', 'tag', 'tm', 'sort'] as const

/** The server's limits (server/README.md, "Validation"). */
export const MAX_VALUES = 100
export const MAX_TEXT = 200
const MAX_VALUE_LENGTH = 200

const MONTH = /^(\d{4})-(0[1-9]|1[0-2])$/
const DATE = /^(\d{4})-(\d{2})-(\d{2})$/
const DAY_OF_YEAR = /^(\d{2})-(\d{2})$/
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i

/** What `placeIds` takes: a GeoNames number, a personal place's UUID, or one of the two words. */
export const isPlaceId = (value: string) => value === 'none' || value === 'unnamed' || /^[1-9]\d{0,9}$/.test(value) || UUID.test(value)

const DAYS_IN_MONTH = [31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]

export const isValidMonth = (value: string) => {
  const match = MONTH.exec(value)
  return !!match && Number(match[1]) >= 1 && Number(match[1]) <= 9998
}

/** A real calendar date (proleptic Gregorian), years 1 to 9998. */
export function isValidDate(value: string): boolean {
  const match = DATE.exec(value)
  if (!match) return false
  const [y, m, d] = [Number(match[1]), Number(match[2]), Number(match[3])]
  if (y < 1 || y > 9998 || m < 1 || m > 12 || d < 1) return false
  const leap = (y % 4 === 0 && y % 100 !== 0) || y % 400 === 0
  return d <= (m === 2 ? (leap ? 29 : 28) : DAYS_IN_MONTH[m - 1])
}

/** `MM-DD` that exists in some year (`02-29` included). */
export function isValidDayOfYear(value: string): boolean {
  const match = DAY_OF_YEAR.exec(value)
  if (!match) return false
  const [m, d] = [Number(match[1]), Number(match[2])]
  return m >= 1 && m <= 12 && d >= 1 && d <= DAYS_IN_MONTH[m - 1]
}

/** The day after a `YYYY-MM-DD` (the server's `takenTo` is exclusive). */
export function nextDay(date: string): string {
  const [y, m, d] = date.split('-').map(Number)
  const next = new Date(0)
  // setUTCFullYear, not Date.UTC: the latter reads years 0 to 99 as 1900 to 1999.
  next.setUTCFullYear(y, m - 1, d + 1)
  const yy = String(next.getUTCFullYear()).padStart(4, '0')
  return `${yy}-${String(next.getUTCMonth() + 1).padStart(2, '0')}-${String(next.getUTCDate()).padStart(2, '0')}`
}

/** The day before a `YYYY-MM-DD`: the inverse of `nextDay`. */
export function previousDay(date: string): string {
  const [y, m, d] = date.split('-').map(Number)
  const at = new Date(0)
  at.setUTCFullYear(y, m - 1, d - 1)
  return `${String(at.getUTCFullYear()).padStart(4, '0')}-${String(at.getUTCMonth() + 1).padStart(2, '0')}-${String(at.getUTCDate()).padStart(2, '0')}`
}

const unique = <T,>(values: T[]): T[] => [...new Set(values)]

export type ParseResult = {
  state: FilterState
  /** Some parameter held a value that was dropped. */
  invalid: boolean
}

/** Reads the filter state from a URL query. Never throws: what cannot be read is dropped and `invalid` is set. */
export function parseFilters(params: URLSearchParams): ParseResult {
  let invalid = false
  const state: FilterState = { ...EMPTY_FILTERS }
  const commaList = (name: string): string[] => {
    const raw = params.getAll(name).flatMap((v) => v.split(','))
    return raw.map((v) => v.trim()).filter((v) => v !== '')
  }
  /** Keeps the values that pass `ok`; marks the link invalid when any did not, or there were too many. */
  const keep = <T extends string>(values: string[], ok: (v: string) => boolean): T[] => {
    const good = values.filter(ok)
    if (good.length !== values.length) invalid = true
    const out = unique(good)
    if (out.length > MAX_VALUES) invalid = true
    return out.slice(0, MAX_VALUES) as T[]
  }

  const q = params.get('q') ?? ''
  state.q = q.length > MAX_TEXT ? ((invalid = true), q.slice(0, MAX_TEXT)) : q

  state.years = keep(commaList('y'), (v) => /^\d{1,4}$/.test(v) && Number(v) >= 1 && Number(v) <= 9998).map(Number)
  state.months = keep(commaList('m'), isValidMonth)

  const from = params.get('from')
  const to = params.get('to')
  if (from !== null) {
    if (isValidDate(from)) state.from = from
    else invalid = true
  }
  if (to !== null) {
    if (isValidDate(to)) state.to = to
    else invalid = true
  }
  if (state.from && state.to && state.from > state.to) {
    // An inverted range: the server would refuse it.
    state.from = null
    state.to = null
    invalid = true
  }
  const otd = params.get('otd')
  if (otd !== null) {
    if (isValidDayOfYear(otd)) state.onThisDay = otd
    else invalid = true
  }

  state.kinds = keep<Kind>(commaList('type'), (v) => (KINDS as readonly string[]).includes(v))
  state.orientations = keep<Orientation>(commaList('orient'), (v) => (ORIENTATIONS as readonly string[]).includes(v))

  const text = (v: string) => v.length <= MAX_VALUE_LENGTH
  state.makes = keep(params.getAll('make').filter((v) => v !== ''), text)
  state.models = keep(params.getAll('cam').filter((v) => v !== ''), text)
  state.lenses = keep(params.getAll('lens'), text)
  state.fileTypes = keep(
    params.getAll('ft').map((v) => v.toLowerCase()),
    (v) => /^[a-z0-9.+-]+\/[a-z0-9.+-]+$/.test(v) && v.length <= MAX_VALUE_LENGTH,
  )
  state.uploadedBy = keep(params.getAll('by'), (v) => UUID.test(v))
  state.albums = keep(commaList('album'), (v) => UUID.test(v))

  state.personIds = keep(commaList('person'), (v) => UUID.test(v))
  if (params.get('pm') === 'all') state.peopleMatch = 'all'

  state.tagIds = keep(commaList('tag').map((v) => v.toLowerCase()), (v) => UUID.test(v))
  if (params.get('tm') === 'all') state.tagsMatch = 'all'

  state.places = keep(commaList('place'), isPlaceId)

  const loc = params.get('loc')
  if (loc === 'yes') state.location = 'with'
  else if (loc === 'no') state.location = 'without'
  else if (loc !== null) invalid = true

  const sort = params.get('sort')
  if (sort !== null) {
    if (sort === 'album' || (SORTS as readonly string[]).includes(sort)) state.sort = sort as SortKey
    else invalid = true
  }
  return { state, invalid }
}

/**
 * Writes the state into a copy of `base`, replacing every filter parameter and leaving the others. Lists are written
 * in a canonical order, so the same filter always gives the same URL (and the same loader).
 */
export function writeFilters(base: URLSearchParams, state: FilterState): URLSearchParams {
  const next = new URLSearchParams(base)
  for (const name of FILTER_PARAMS) next.delete(name)
  if (state.q) next.set('q', state.q)
  if (state.years.length) next.set('y', [...state.years].sort((a, b) => b - a).join(','))
  if (state.months.length) next.set('m', [...state.months].sort().reverse().join(','))
  if (state.from) next.set('from', state.from)
  if (state.to) next.set('to', state.to)
  if (state.onThisDay) next.set('otd', state.onThisDay)
  if (state.kinds.length) next.set('type', KINDS.filter((k) => state.kinds.includes(k)).join(','))
  for (const v of [...state.makes].sort()) next.append('make', v)
  for (const v of [...state.models].sort()) next.append('cam', v)
  for (const v of [...state.lenses].sort()) next.append('lens', v)
  if (state.places.length) next.set('place', [...state.places].sort().join(','))
  if (state.location) next.set('loc', state.location === 'with' ? 'yes' : 'no')
  for (const v of [...state.fileTypes].sort()) next.append('ft', v)
  if (state.orientations.length) next.set('orient', ORIENTATIONS.filter((o) => state.orientations.includes(o)).join(','))
  for (const v of [...state.uploadedBy].sort()) next.append('by', v)
  if (state.albums.length) next.set('album', [...state.albums].sort().join(','))
  if (state.personIds.length) next.set('person', [...state.personIds].sort().join(','))
  if (state.peopleMatch === 'all') next.set('pm', 'all')
  if (state.tagIds.length) next.set('tag', [...state.tagIds].sort().join(','))
  if (state.tagsMatch === 'all') next.set('tm', 'all')
  if (state.sort !== DEFAULT_SORT) next.set('sort', state.sort)
  return next
}

/** The shared filter of the server (camelCase body), without the page's scope (favorites, album) and without `q`. */
export type ServerFilter = {
  years?: number[]
  months?: string[]
  takenFrom?: string
  takenTo?: string
  onThisDay?: string
  kinds?: Kind[]
  cameraMakes?: string[]
  cameraModels?: string[]
  lenses?: string[]
  placeIds?: string[]
  hasLocation?: boolean
  fileTypes?: string[]
  orientations?: Orientation[]
  uploadedBy?: string[]
  albumIds?: string[]
  personIds?: string[]
  /** `any` when left out. */
  peopleMatch?: PeopleMatch
  tagIds?: string[]
  /** `any` when left out. */
  tagsMatch?: TagsMatch
}

/** The state as the server's filter fields; only what is set, in a canonical order (it is part of a cache key). */
export function toServerFilter(state: FilterState): ServerFilter {
  const out: ServerFilter = {}
  if (state.years.length) out.years = [...state.years].sort((a, b) => b - a)
  if (state.months.length) out.months = [...state.months].sort().reverse()
  if (state.from) out.takenFrom = state.from
  if (state.to) out.takenTo = nextDay(state.to)
  if (state.onThisDay) out.onThisDay = state.onThisDay
  if (state.kinds.length) out.kinds = KINDS.filter((k) => state.kinds.includes(k))
  if (state.makes.length) out.cameraMakes = [...state.makes].sort()
  if (state.models.length) out.cameraModels = [...state.models].sort()
  if (state.lenses.length) out.lenses = [...state.lenses].sort()
  if (state.places.length) out.placeIds = [...state.places].sort()
  if (state.location) out.hasLocation = state.location === 'with'
  if (state.fileTypes.length) out.fileTypes = [...state.fileTypes].sort()
  if (state.orientations.length) out.orientations = ORIENTATIONS.filter((o) => state.orientations.includes(o))
  if (state.uploadedBy.length) out.uploadedBy = [...state.uploadedBy].sort()
  if (state.albums.length) out.albumIds = [...state.albums].sort()
  if (state.personIds.length) out.personIds = [...state.personIds].sort()
  if (state.personIds.length > 1 && state.peopleMatch === 'all') out.peopleMatch = 'all'
  if (state.tagIds.length) out.tagIds = [...state.tagIds].sort()
  if (state.tagIds.length > 1 && state.tagsMatch === 'all') out.tagsMatch = 'all'
  return out
}

/** The facets of the bar. `date` covers years, months, the range and On this day. */
export type FacetId = 'date' | 'kind' | 'camera' | 'lens' | 'place' | 'location' | 'orientation' | 'fileType' | 'album' | 'uploadedBy' | 'people' | 'tags'

/** How many values are chosen in a facet (the badge on its button). */
export function facetCount(state: FilterState, facet: FacetId): number {
  switch (facet) {
    case 'date':
      return state.years.length + state.months.length + (state.from || state.to ? 1 : 0) + (state.onThisDay ? 1 : 0)
    case 'kind':
      return state.kinds.length
    case 'camera':
      return state.makes.length + state.models.length
    case 'lens':
      return state.lenses.length
    case 'place':
      return state.places.length
    case 'location':
      return state.location ? 1 : 0
    case 'orientation':
      return state.orientations.length
    case 'fileType':
      return state.fileTypes.length
    case 'album':
      return state.albums.length
    case 'uploadedBy':
      return state.uploadedBy.length
    case 'people':
      return state.personIds.length
    case 'tags':
      return state.tagIds.length
  }
}

/** The state with one facet emptied. */
export function clearFacet(state: FilterState, facet: FacetId): FilterState {
  switch (facet) {
    case 'date':
      return { ...state, years: [], months: [], from: null, to: null, onThisDay: null }
    case 'kind':
      return { ...state, kinds: [] }
    case 'camera':
      return { ...state, makes: [], models: [] }
    case 'lens':
      return { ...state, lenses: [] }
    case 'place':
      return { ...state, places: [] }
    case 'location':
      return { ...state, location: null }
    case 'orientation':
      return { ...state, orientations: [] }
    case 'fileType':
      return { ...state, fileTypes: [] }
    case 'album':
      return { ...state, albums: [] }
    case 'uploadedBy':
      return { ...state, uploadedBy: [] }
    case 'people':
      return { ...state, personIds: [], peopleMatch: 'any' }
    case 'tags':
      return { ...state, tagIds: [], tagsMatch: 'any' }
  }
}

export const FACETS: readonly FacetId[] = ['date', 'kind', 'camera', 'lens', 'place', 'location', 'orientation', 'fileType', 'album', 'uploadedBy', 'people', 'tags']

/** Filters in use, the search text included (not the sort). */
export function activeFilterCount(state: FilterState): number {
  return FACETS.reduce((n, f) => n + facetCount(state, f), 0) + (state.q.trim() ? 1 : 0)
}

/** Everything cleared, the sort kept (Clear all removes filters and the search text, not the order). */
export const clearAll = (state: FilterState): FilterState => ({ ...EMPTY_FILTERS, sort: state.sort })

/** Adds or removes one value of a list. */
export function toggleValue<T>(values: readonly T[], value: T): T[] {
  return values.includes(value) ? values.filter((v) => v !== value) : [...values, value]
}

/** Date sorts group by day, month or year; name and size orders are one flat run of justified rows. */
export const isDateSort = (sort: SortKey) => sort.startsWith('taken') || sort.startsWith('uploaded')

/**
 * One chip of the chip row. Up to three values of a facet are a chip each; more collapse into one chip for the
 * facet ("Camera: 5 selected"), which removes them all.
 */
export type ChipSpec =
  | { kind: 'search'; key: string; value: string; remove: (s: FilterState) => FilterState }
  | { kind: 'value'; key: string; facet: FacetId; field: ChipField; value: string; remove: (s: FilterState) => FilterState }
  | { kind: 'many'; key: string; facet: FacetId; count: number; remove: (s: FilterState) => FilterState }

/** What a chip's value is, so the bar can label it ("Year: 2024", "Make: Canon"). */
export type ChipField = 'year' | 'month' | 'range' | 'onThisDay' | 'kind' | 'make' | 'model' | 'lens' | 'place' | 'location' | 'fileType' | 'orientation' | 'album' | 'uploadedBy' | 'person' | 'tag'

export const COLLAPSE_AFTER = 3

export function chipsOf(state: FilterState): ChipSpec[] {
  const chips: ChipSpec[] = []
  if (state.q.trim()) chips.push({ kind: 'search', key: 'q', value: state.q.trim(), remove: (s) => ({ ...s, q: '' }) })
  const group = (facet: FacetId, values: ChipSpec[]) => {
    if (values.length > COLLAPSE_AFTER) chips.push({ kind: 'many', key: `${facet}:*`, facet, count: values.length, remove: (s) => clearFacet(s, facet) })
    else chips.push(...values)
  }
  const value = (facet: FacetId, field: ChipField, v: string, remove: (s: FilterState) => FilterState): ChipSpec => ({
    kind: 'value',
    key: `${field}:${v}`,
    facet,
    field,
    value: v,
    remove,
  })

  const date: ChipSpec[] = []
  for (const y of [...state.years].sort((a, b) => b - a)) date.push(value('date', 'year', String(y), (s) => ({ ...s, years: s.years.filter((x) => x !== y) })))
  for (const m of [...state.months].sort().reverse()) date.push(value('date', 'month', m, (s) => ({ ...s, months: s.months.filter((x) => x !== m) })))
  if (state.from || state.to) date.push(value('date', 'range', `${state.from ?? ''}/${state.to ?? ''}`, (s) => ({ ...s, from: null, to: null })))
  if (state.onThisDay) date.push(value('date', 'onThisDay', state.onThisDay, (s) => ({ ...s, onThisDay: null })))
  group('date', date)

  group('kind', KINDS.filter((k) => state.kinds.includes(k)).map((k) => value('kind', 'kind', k, (s) => ({ ...s, kinds: s.kinds.filter((x) => x !== k) }))))
  group('camera', [
    ...state.makes.map((v) => value('camera', 'make', v, (s) => ({ ...s, makes: s.makes.filter((x) => x !== v) }))),
    ...state.models.map((v) => value('camera', 'model', v, (s) => ({ ...s, models: s.models.filter((x) => x !== v) }))),
  ])
  group('lens', state.lenses.map((v) => value('lens', 'lens', v, (s) => ({ ...s, lenses: s.lenses.filter((x) => x !== v) }))))
  group('place', state.places.map((v) => value('place', 'place', v, (s) => ({ ...s, places: s.places.filter((x) => x !== v) }))))
  if (state.location) group('location', [value('location', 'location', state.location, (s) => ({ ...s, location: null }))])
  group(
    'orientation',
    ORIENTATIONS.filter((o) => state.orientations.includes(o)).map((o) => value('orientation', 'orientation', o, (s) => ({ ...s, orientations: s.orientations.filter((x) => x !== o) }))),
  )
  group('fileType', state.fileTypes.map((v) => value('fileType', 'fileType', v, (s) => ({ ...s, fileTypes: s.fileTypes.filter((x) => x !== v) }))))
  group('album', state.albums.map((v) => value('album', 'album', v, (s) => ({ ...s, albums: s.albums.filter((x) => x !== v) }))))
  group('uploadedBy', state.uploadedBy.map((v) => value('uploadedBy', 'uploadedBy', v, (s) => ({ ...s, uploadedBy: s.uploadedBy.filter((x) => x !== v) }))))
  group('people', state.personIds.map((v) => value('people', 'person', v, (s) => ({ ...s, personIds: s.personIds.filter((x) => x !== v) }))))
  group('tags', state.tagIds.map((v) => value('tags', 'tag', v, (s) => ({ ...s, tagIds: s.tagIds.filter((x) => x !== v) }))))
  return chips
}

/** A short name for a MIME type: `image/jpeg` is JPEG, `image/x-canon-cr2` is CR2, `video/quicktime` is MOV. */
export function fileTypeLabel(mime: string): string {
  const known: Record<string, string> = {
    'image/jpeg': 'JPEG',
    'image/svg+xml': 'SVG',
    'video/quicktime': 'MOV',
    'video/x-msvideo': 'AVI',
    'video/x-matroska': 'MKV',
    'image/heic-sequence': 'HEIC',
    'image/heif-sequence': 'HEIF',
  }
  if (known[mime]) return known[mime]
  const sub = mime.split('/')[1] ?? mime
  const last = sub.replace(/^x-/, '').split('-').at(-1) ?? sub
  return last.toUpperCase()
}

/** Today's `MM-DD` on the viewer's calendar (On this day). */
export function todayDayOfYear(now = new Date()): string {
  return `${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`
}
