import { readFileSync } from 'node:fs'
import { deflateSync } from 'node:zlib'
import type { Page, Route } from '@playwright/test'
import type { AssetRow } from '../src/store/api'
import { previewEdit, type DateEdit } from '../src/dates/edit'
import { moveInOrder } from '../src/timeline/reorder'
import { encodeIndex, MEDIA_TYPE } from '../src/timeline/format'
import { entryFromRow } from '../src/timeline/indexStore'
import { inPlaces, placeFacet } from './placesMock'

// A mocked OpenPhotos server library for the browser tests (OP-030, OP-031, OP-040, OP-041): pages, the change feed
// and live updates, media, favorites, date corrections (OP-042), trash (list, restore, purge, empty), the storage meter and albums. The contract is server/README.md, "Library API" and "Live
// updates"; the real stack is covered by the server's tests and the CI integration job.

export const PNG = readFileSync(new URL('./fixtures/sunset.png', import.meta.url))
const THUMBHASH = 'IosCBYBoZluJiIiEd5iIgFiMoLUH'

export type Row = Record<string, unknown> & { id: string; sortKey: string; favorite: boolean; rev: number; fileName: string }

/** The id of row `n`: a UUID (the timeline index carries ids as 16 bytes), ending in n so it reads in a test. */
export const idOf = (n: number, kind = 'a') => `00000000-0000-4000-${kind === 'a' ? '8000' : '9000'}-${String(n).padStart(12, '0')}`
/** n of an id made by `idOf`. */
export const nOf = (id: string) => Number(id.slice(-12))

/** Row `n` of the library; higher n is newer. Ids sort with n. */
export function makeRow(n: number, over: Partial<Row> = {}): Row {
  const id = idOf(n)
  const minute = String(n % 60).padStart(2, '0')
  return {
    id,
    kind: 'photo',
    mime: 'image/jpeg',
    fileName: `IMG_${String(n).padStart(4, '0')}.jpg`,
    isRaw: false,
    pair: null,
    takenAt: { local: `2024-03-01T10:${minute}:00`, tzOffsetMin: 60, source: 'exif' },
    sortKey: `2024-03-01T10:00:00.${String(n).padStart(6, '0')}`,
    uploadedAt: '2024-04-01T00:00:00Z',
    width: 400,
    height: 300,
    durationMs: null,
    thumbhash: THUMBHASH,
    color: '#c08850',
    favorite: false,
    rev: 1,
    previewStatus: 'ready',
    previewError: null,
    videoStatus: null,
    // Even rows have the sized thumbnails; odd ones are not backfilled yet and list only `thumb`.
    variants: n % 2 ? { original: `o${n}`, thumb: `t${n}`, preview: `p${n}` } : { original: `o${n}`, thumb: `t${n}`, thumb_s: `s${n}`, thumb_m: `m${n}`, preview: `p${n}` },
    mine: true,
    ownerName: null,
    ...over,
  }
}

/** `order`: the manual order (OP-041), once something was moved. */
export type Album = { id: string; name: string; members: Set<string>; coverAssetId?: string | null; order?: string[] }

export type Mock = {
  rows: Row[]
  /** The People facet, on a server that groups them (peopleMock.ts); the rows then have the ids in `people`. */
  peopleFacet?: (scope: Row[], q: FilterBody) => unknown[]
  /** The Tags facet, on a server that has tags (tagsMock.ts); the rows then have `tags` and `tagNames`. */
  tagsFacet?: (scope: Row[], q: FilterBody) => unknown[]
  /** Ids asked for through `POST /api/assets/rows` (the timeline's tiles near the viewport), per request. */
  rowRequests: string[][]
  /** The rows of an album someone else shared with this user (the sharing mock sets it); their items are foreign. */
  sharedAlbumRows: (albumId: string) => Row[] | undefined
  /** Every row of the albums shared with this user (for `POST /api/assets/rows`). */
  sharedRows?: () => Row[]
  albums: Album[]
  seq: number
  changed: Map<string, number>
  thumbs: string[]
  thumbVariants: string[]
  /** Rows in the trash, oldest trashed first (restore puts them back, purge and empty delete them). */
  trashed: Row[]
  /** Days left shown for a trashed row (default 30). */
  daysLeft: Map<string, number>
  retentionDays: number
  /** Bytes the mock says each photo takes: its original and its previews and thumbnails. */
  bytesPerPhoto: { original: number; derivative: number }
  /** Originals the browser downloaded (`?download=1`), in order, with the time each download started. */
  downloads: Array<{ id: string; at: number }>
  requests: Array<{ method: string; path: string; body: unknown; headers: Record<string, string> }>
  /** Deep-zoom tiles asked for (OP-039), as `level/x_y`, and the most that were in flight at once. */
  tileRequests: string[]
  tileMaxInflight: number
  /** How long a tile takes to answer (so requests overlap and concurrency shows). */
  tileDelayMs: number
  /** Extra fields for an asset's detail (`metadata`, `previewSource`…), by id. */
  details: Map<string, Record<string, unknown>>
  /** The preview served for an id instead of the small fixture (a 2048 px picture, as the server makes). */
  previews: Map<string, Buffer>
  /** Bodies of `POST /api/facets`, in order. */
  facetRequests: FilterBody[]
}

// --- Filters, sorts and facets (OP-036, server/README.md "Filters and facets") ------------------------------------
// Rows may carry mock-only facts the real rows do not list: `cameraMake`, `cameraModel`, `lens`, `hasLocation`,
// `placeId` (placesMock.ts), `bytes` and `uploadedBy` ({id, name}). The rules follow the server's: AND across fields, OR within a list, and
// counts per facet computed with that facet's own selection left out.

export type FilterBody = {
  favorite?: boolean
  albumId?: string
  albumIds?: string[]
  q?: string
  years?: number[]
  months?: string[]
  takenFrom?: string
  takenTo?: string
  onThisDay?: string
  kinds?: string[]
  cameraMakes?: string[]
  cameraModels?: string[]
  lenses?: string[]
  hasLocation?: boolean
  placeIds?: string[]
  fileTypes?: string[]
  orientations?: string[]
  uploadedBy?: string[]
  personIds?: string[]
  peopleMatch?: 'any' | 'all'
  tagIds?: string[]
  tagsMatch?: 'any' | 'all'
  sort?: string
}

const FACET_FIELDS = ['favorite', 'albumId', 'albumIds', 'q', 'years', 'months', 'takenFrom', 'takenTo', 'onThisDay', 'kinds', 'cameraMakes', 'cameraModels', 'lenses', 'hasLocation', 'placeIds', 'fileTypes', 'orientations', 'uploadedBy', 'personIds', 'peopleMatch', 'tagIds', 'tagsMatch']
const SORT_KEYS = ['taken-desc', 'taken-asc', 'uploaded-desc', 'uploaded-asc', 'name-asc', 'name-desc', 'size-desc', 'size-asc']

/** The server's 422 codes for what the client must never send. */
function invalidFilter(q: FilterBody, sortAllowed: boolean): string | null {
  for (const key of Object.keys(q)) if (!FACET_FIELDS.includes(key) && !(sortAllowed && key === 'sort')) return 'extra_forbidden'
  if (q.sort && !SORT_KEYS.includes(q.sort) && !(q.sort === 'album' && q.albumId)) return 'literal_error'
  if (q.months?.some((v) => !/^\d{4}-(0[1-9]|1[0-2])$/.test(v))) return 'invalid_month'
  if (q.takenFrom && q.takenTo && q.takenFrom >= q.takenTo) return 'date_range_inverted'
  if (q.kinds?.some((k) => !['photo', 'video', 'raw', 'screenshot'].includes(k))) return 'literal_error'
  return null
}

const SCREENSHOT = /^(screenshot|screen[_ ]shot|bildschirmfoto|capture d_cran)/i

function orientationOf(r: Row): string[] {
  const w = Number(r.width ?? 0)
  const h = Number(r.height ?? 0)
  if (!w || !h) return []
  const out: string[] = []
  if (Math.abs(w - h) <= 0.02 * Math.max(w, h)) out.push('square')
  else out.push(w > h ? 'landscape' : 'portrait')
  if (Math.max(w, h) >= 2.5 * Math.min(w, h)) out.push('panorama')
  return out
}

function kindsOf(r: Row): string[] {
  const out = [String(r.kind)]
  if (r.isRaw || r.pair) out.push('raw')
  if (r.kind === 'photo' && SCREENSHOT.test(r.fileName)) out.push('screenshot')
  return out
}

type Facet = 'date' | 'kind' | 'cameraMake' | 'cameraModel' | 'lens' | 'location' | 'place' | 'fileType' | 'orientation' | 'favorite' | 'uploadedBy' | 'people' | 'tags'

/** Whether a row passes the filter, leaving out the selection of one facet (for its counts). */
export function matchesFilter(r: Row, q: FilterBody, skip?: Facet): boolean {
  const local = r.sortKey
  if (skip !== 'favorite' && q.favorite && !r.favorite) return false
  if (q.q && ![r.fileName, ...((r.tagNames ?? []) as string[])].some((name) => name.toLowerCase().includes(q.q!.toLowerCase()))) return false
  if (skip !== 'date') {
    if ((q.years?.length || q.months?.length) && !(q.years?.includes(Number(local.slice(0, 4))) || q.months?.includes(local.slice(0, 7)))) return false
    if (q.takenFrom && local < q.takenFrom) return false
    if (q.takenTo && local >= q.takenTo) return false
    if (q.onThisDay && local.slice(5, 10) !== q.onThisDay) return false
  }
  if (skip !== 'kind' && q.kinds?.length && !kindsOf(r).some((k) => q.kinds!.includes(k))) return false
  if (skip !== 'cameraMake' && q.cameraMakes?.length && !q.cameraMakes.includes(String(r.cameraMake ?? ''))) return false
  if (skip !== 'cameraModel' && q.cameraModels?.length && !q.cameraModels.includes(String(r.cameraModel ?? ''))) return false
  if (skip !== 'lens' && q.lenses?.length && !q.lenses.includes(String(r.lens ?? ''))) return false
  if (skip !== 'location' && typeof q.hasLocation === 'boolean' && !!r.hasLocation !== q.hasLocation) return false
  if (skip !== 'place' && q.placeIds?.length && !inPlaces(r, q.placeIds)) return false
  if (skip !== 'fileType' && q.fileTypes?.length && !q.fileTypes.includes(String(r.mime).toLowerCase())) return false
  if (skip !== 'orientation' && q.orientations?.length && !orientationOf(r).some((o) => q.orientations!.includes(o))) return false
  const by = r.uploadedBy as { id: string } | undefined
  if (skip !== 'uploadedBy' && q.uploadedBy?.length && !(by && q.uploadedBy.includes(by.id))) return false
  if (skip !== 'people' && q.personIds?.length) {
    const who = (r.people ?? []) as string[]
    if (!(q.peopleMatch === 'all' ? q.personIds.every((p) => who.includes(p)) : q.personIds.some((p) => who.includes(p)))) return false
  }
  if (skip !== 'tags' && q.tagIds?.length) {
    const tags = (r.tags ?? []) as string[]
    if (!(q.tagsMatch === 'all' ? q.tagIds.every((id) => tags.includes(id)) : q.tagIds.some((id) => tags.includes(id)))) return false
  }
  return true
}

/** The server's orders: each key, then the id in the same direction. */
export function sortRows(rows: Row[], sort: string): Row[] {
  const value = (r: Row): string | number =>
    sort.startsWith('uploaded') ? String(r.uploadedAt) : sort.startsWith('name') ? r.fileName.toLowerCase() : sort.startsWith('size') ? Number(r.bytes ?? 0) : r.sortKey
  const dir = sort.endsWith('-asc') ? 1 : -1
  return [...rows].sort((a, b) => {
    const va = value(a)
    const vb = value(b)
    if (va !== vb) return (va < vb ? -1 : 1) * dir
    return (a.id < b.id ? -1 : 1) * dir
  })
}

function countBy(rows: Row[], values: (r: Row) => string[]): Map<string, number> {
  const out = new Map<string, number>()
  for (const r of rows) for (const v of values(r)) out.set(v, (out.get(v) ?? 0) + 1)
  return out
}

const listed = (counts: Map<string, number>, selected: string[] = []) => {
  for (const s of selected) if (!counts.has(s)) counts.set(s, 0)
  return [...counts].map(([value, count]) => ({ value, count })).sort((a, b) => b.count - a.count || (a.value < b.value ? -1 : 1))
}

/** `POST /api/facets` over a scope (the library, or an album's members). */
export function facetsOf(scope: Row[], q: FilterBody, seq: number) {
  const without = (facet: Facet) => scope.filter((r) => matchesFilter(r, q, facet))
  const dated = without('date')
  const years = new Map<number, Map<string, number>>()
  for (const r of dated) {
    const y = Number(r.sortKey.slice(0, 4))
    const months = years.get(y) ?? new Map<string, number>()
    months.set(r.sortKey.slice(0, 7), (months.get(r.sortKey.slice(0, 7)) ?? 0) + 1)
    years.set(y, months)
  }
  const kinds = countBy(without('kind'), kindsOf)
  const orientations = countBy(without('orientation'), orientationOf)
  const located = without('location')
  const uploaders = new Map<string, { id: string; name: string; count: number }>()
  for (const r of without('uploadedBy')) {
    const by = r.uploadedBy as { id: string; name: string } | undefined
    if (!by) continue
    const entry = uploaders.get(by.id) ?? { ...by, count: 0 }
    entry.count++
    uploaders.set(by.id, entry)
  }
  const models = new Map<string, { make: string; value: string; count: number }>()
  for (const r of without('cameraModel')) {
    if (!r.cameraModel) continue
    const entry = models.get(String(r.cameraModel)) ?? { make: String(r.cameraMake ?? ''), value: String(r.cameraModel), count: 0 }
    entry.count++
    models.set(entry.value, entry)
  }
  return {
    total: scope.filter((r) => matchesFilter(r, q)).length,
    syncToken: String(seq),
    facets: {
      date: {
        years: [...years]
          .sort((a, b) => b[0] - a[0])
          .map(([year, months]) => ({
            year,
            count: [...months.values()].reduce((a, b) => a + b, 0),
            months: [...months].sort((a, b) => (a[0] < b[0] ? 1 : -1)).map(([month, count]) => ({ month, count })),
          })),
      },
      kind: ['photo', 'video', 'raw', 'screenshot'].map((value) => ({ value, count: kinds.get(value) ?? 0 })),
      cameraMake: listed(countBy(without('cameraMake'), (r) => (r.cameraMake ? [String(r.cameraMake)] : [])), q.cameraMakes),
      cameraModel: [...models.values()],
      lens: listed(countBy(without('lens'), (r) => (r.cameraModel ? [String(r.lens ?? '')] : [])), q.lenses),
      location: { withLocation: located.filter((r) => r.hasLocation).length, withoutLocation: located.filter((r) => !r.hasLocation).length },
      place: placeFacet(without('place')),
      fileType: listed(countBy(without('fileType'), (r) => [String(r.mime).toLowerCase()]), q.fileTypes),
      orientation: ['landscape', 'portrait', 'square', 'panorama'].map((value) => ({ value, count: orientations.get(value) ?? 0 })),
      favorite: without('favorite').filter((r) => r.favorite).length,
      album: [],
      uploadedBy: [...uploaders.values()],
    },
  }
}

const json = (route: Route, status: number, body: unknown) =>
  route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) }).catch(() => {})

type Taken = { local: string | null; tzOffsetMin: number | null; source: string | null }

/** One row after a date edit, as the server stores it (`openphotos.library.dates`); null when it cannot take the edit. */
function redate(r: Row, edit: DateEdit): Row | null {
  const taken = r.takenAt as Taken
  const original = (r.takenAtOriginal ?? null) as Taken | null
  const result = previewEdit(taken, edit, original)
  if (!result.ok) return null
  if (edit.mode === 'revert') {
    if (taken.source !== 'user') return r
    return { ...r, takenAt: original!, takenAtOriginal: null, sortKey: `${original!.local}.${r.sortKey.split('.')[1] ?? '000000'}`, rev: r.rev + 1 }
  }
  const keep = taken.source === 'user' ? original : taken
  return { ...r, takenAt: { local: result.local, tzOffsetMin: result.tzOffsetMin, source: 'user' }, takenAtOriginal: keep, sortKey: `${result.local}.${r.sortKey.split('.')[1] ?? '000000'}`, rev: r.rev + 1 }
}

const order = (a: Row, b: Row) => (a.sortKey < b.sortKey ? 1 : a.sortKey > b.sortKey ? -1 : a.id < b.id ? 1 : -1)

/** The album's items as the server orders them: what was arranged, then the rest by capture time. */
export function albumOrder(m: Mock, a: Album): string[] {
  const members = [...m.rows].filter((r) => a.members.has(r.id)).sort((x, y) => -order(x, y))
  const arranged = (a.order ?? []).filter((id) => a.members.has(id))
  return [...arranged, ...members.map((r) => r.id).filter((id) => !arranged.includes(id))]
}

export function albumOut(m: Mock, a: Album) {
  const chosen = a.coverAssetId ? m.rows.find((r) => r.id === a.coverAssetId) : undefined
  const cover = chosen ?? [...m.rows].sort(order).find((r) => a.members.has(r.id))
  const now = '2024-05-01T00:00:00Z'
  return {
    id: a.id,
    name: a.name,
    count: m.rows.filter((r) => a.members.has(r.id)).length,
    cover: cover ? { assetId: cover.id, thumb: (cover.variants as Record<string, string>).thumb } : null,
    coverAssetId: a.coverAssetId ?? null,
    createdAt: now,
    updatedAt: now,
  }
}

export type MockOptions = {
  /** The signed-in user's role; owners and admins get the server total from the storage meter. */
  role?: 'member' | 'admin' | 'owner'
}

export async function mockLibrary(page: Page, rows: Row[], options: MockOptions = {}): Promise<Mock> {
  const role = options.role ?? 'member'
  const m: Mock = {
    rows: [...rows],
    rowRequests: [],
    sharedAlbumRows: () => undefined,
    albums: [],
    seq: 1,
    changed: new Map(),
    thumbs: [],
    thumbVariants: [],
    trashed: [],
    daysLeft: new Map(),
    retentionDays: 30,
    bytesPerPhoto: { original: 1_000_000, derivative: 200_000 },
    downloads: [],
    facetRequests: [],
    requests: [],
    tileRequests: [],
    tileMaxInflight: 0,
    tileDelayMs: 0,
    details: new Map(),
    previews: new Map(),
  }
  let tileInflight = 0
  const touch = (id: string) => m.changed.set(id, ++m.seq)
  // Downloads are seen as the browser's download events (a download request does not always pass the route).
  page.on('download', (download) => {
    const original = /^\/api\/assets\/([^/]+)\/original$/.exec(new URL(download.url()).pathname)
    if (original) m.downloads.push({ id: original[1]!, at: Date.now() })
  })
  await page.route('**/api/**', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const path = url.pathname
    const method = request.method()
    let body: unknown = null
    try {
      body = request.postDataJSON()
    } catch {
      body = null
    }
    m.requests.push({ method, path, body, headers: request.headers() })

    if (path === '/api/health') return json(route, 200, { status: 'ok', version: 'test' })
    if (path === '/api/auth/setup/status') return json(route, 200, { needsSetup: false, setupTokenRequired: true })
    if (path === '/api/auth/get-session') {
      return json(route, 200, {
        session: { id: 's1', token: 't', userId: 'u1', createdAt: new Date().toISOString() },
        user: { id: 'u1', email: 'm@example.com', name: 'Max', role },
      })
    }
    if (path === '/api/me') {
      return json(route, 200, { id: 'u1', email: 'm@example.com', displayName: 'Max', role, libraryId: 'l1', createdAt: '2026-01-01T00:00:00Z' })
    }
    if (path === '/api/uploads' && method === 'GET') return json(route, 200, [])
    if (path === '/api/uploads/check') return json(route, 200, { known: {} })
    if (path === '/api/uploads' && method === 'POST') {
      // Every file is already on the server (the SHA-256 dedupe): the upload finishes at once with its asset.
      const b = body as { fileName: string }
      const n = 90_000 + m.rows.length
      const r = makeRow(n, { fileName: b.fileName })
      m.rows.push(r)
      touch(r.id)
      return json(route, 200, { duplicate: true, assetId: r.id, upload: null })
    }

    // Live updates: each connection gets the latest change and closes; EventSource reconnects after `retry`.
    if (path === '/api/events') {
      return route
        .fulfill({
          status: 200,
          headers: { 'content-type': 'text/event-stream', 'cache-control': 'no-cache' },
          body: `retry: 300\n\nid: ${m.seq}\nevent: change\ndata: {"seq":${m.seq}}\n\n`,
        })
        .catch(() => {})
    }
    if (path === '/api/library') {
      return json(route, 200, { assets: m.rows.length, favorites: m.rows.filter((r) => r.favorite).length, albums: m.albums.length, syncToken: String(m.seq) })
    }
    if (path === '/api/assets' || path === '/api/assets/query') {
      const q = path === '/api/assets/query' ? (body as Record<string, unknown>) : Object.fromEntries(url.searchParams)
      const album = (q.album ?? q.albumId) as string | undefined
      const members = album ? m.albums.find((a) => a.id === album)?.members : undefined
      const all = m.rows
        .filter((r) => !(q.favorite === true || q.favorite === 'true') || r.favorite)
        .filter((r) => !members || members.has(r.id))
        .sort(order)
      const limit = Number(q.limit ?? 100)
      const start = q.cursor ? all.findIndex((r) => r.id === q.cursor) + 1 : 0
      const items = all.slice(start, start + limit)
      return json(route, 200, { items, nextCursor: start + limit < all.length ? items.at(-1)!.id : null, syncToken: String(m.seq) })
    }
    // The timeline (OP-034, OP-035): the whole filtered list as one binary index, then rows for the tiles near the
    // viewport. Always a 200: a fulfilled 304 never completes in Playwright's WebKit (the client's revalidation is in
    // the unit tests).
    if ((path === '/api/timeline/index' || path === '/api/facets') && method === 'POST') {
      const q = (body ?? {}) as FilterBody
      const shared = q.albumId ? m.sharedAlbumRows(q.albumId) : undefined
      const members = q.albumId && !shared ? m.albums.find((a) => a.id === q.albumId)?.members : undefined
      if (q.albumId && !shared && !members) return json(route, 404, { detail: { code: 'not_found', message: 'Not found.' } })
      const chosen = q.albumIds ? m.albums.filter((a) => q.albumIds!.includes(a.id)) : null
      const scope = [...(shared ?? m.rows)].filter((r) => (!members || members.has(r.id)) && (!chosen || chosen.some((a) => a.members.has(r.id))))
      const problem = invalidFilter(q, path === '/api/timeline/index')
      if (problem) return json(route, 422, { detail: [{ type: problem, loc: ['body'], msg: problem }] })
      if (path === '/api/facets') {
        m.facetRequests.push(q)
        const counted = facetsOf(scope, q, m.seq)
        const album = m.albums.map((a) => ({ id: a.id, name: a.name, own: true, count: m.rows.filter((r) => a.members.has(r.id) && matchesFilter(r, q)).length }))
        return json(route, 200, { ...counted, facets: { ...counted.facets, album, ...(m.peopleFacet && !shared && { people: m.peopleFacet(scope, q) }), ...(m.tagsFacet && { tags: shared ? [] : m.tagsFacet(scope, q) }) } })
      }
      const matching = scope.filter((r) => matchesFilter(r, q))
      const inOrder = q.sort === 'album' ? albumOrder(m, m.albums.find((a) => a.id === q.albumId)!) : null
      const list = inOrder
        ? [...matching].sort((a, b) => inOrder.indexOf(a.id) - inOrder.indexOf(b.id))
        : sortRows(matching, q.sort ?? 'taken-desc')
      const etag = `"tl1-${m.seq}-${list.length}-${JSON.stringify(q).length}"`
      const own = (r: Row) => m.rows.includes(r)
      const uploaded = (q.sort ?? '').startsWith('uploaded')
      // For an upload-time order the keys are the upload time (server/README.md, "Sort").
      const entries = list.map((r) =>
        entryFromRow((uploaded ? { ...r, sortKey: String(r.uploadedAt).replace(/Z$/, '') } : r) as unknown as AssetRow, !own(r)),
      )
      return route
        .fulfill({
          status: 200,
          headers: { 'content-type': MEDIA_TYPE, etag, 'x-openphotos-index-key': uploaded ? 'uploaded' : 'taken' },
          body: Buffer.from(encodeIndex(entries, m.seq)),
        })
        .catch(() => {})
    }
    if (path === '/api/assets/rows' && method === 'POST') {
      const ids = (body as { ids: string[] }).ids
      m.rowRequests.push(ids)
      const all = [...m.rows, ...(m.sharedRows?.() ?? [])]
      const items = ids.map((id) => all.find((r) => r.id === id)).filter((r): r is Row => !!r)
      return json(route, 200, { items, missing: ids.filter((id) => !items.some((r) => r.id === id)), syncToken: String(m.seq) })
    }
    if (path === '/api/changes') {
      const since = Number(url.searchParams.get('since'))
      const ids = [...m.changed].filter(([, s]) => s > since).map(([id]) => id)
      return json(route, 200, {
        assets: m.rows.filter((r) => ids.includes(r.id)),
        removedAssets: ids.filter((id) => !m.rows.some((r) => r.id === id)),
        albums: [],
        removedAlbums: [],
        next: String(m.seq),
        more: false,
      })
    }
    // Correct dates (OP-042): one photo with If-Match, or up to 1000 by mode.
    const patchDate = /^\/api\/assets\/([^/]+)$/.exec(path)
    if (patchDate && method === 'PATCH') {
      const r = m.rows.find((x) => x.id === patchDate[1])
      if (!r) return json(route, 404, { detail: { code: 'not_found', message: 'Not found.' } })
      const match = request.headers()['if-match']
      if (match && match.replaceAll('"', '') !== String(r.rev)) {
        return json(route, 412, { detail: { code: 'conflict', message: 'Changed.', asset: r } })
      }
      const takenAt = (body as { takenAt: { local: string; timeZone?: string } | null }).takenAt
      const next = redate(r, takenAt ? { mode: 'set', local: takenAt.local, timeZone: takenAt.timeZone ?? null } : { mode: 'revert' })
      if (!next) return json(route, 409, { detail: { code: 'no_original', message: 'No original.' } })
      m.rows[m.rows.indexOf(r)] = next
      touch(next.id)
      return route.fulfill({ status: 200, contentType: 'application/json', headers: { etag: `"${next.rev}"` }, body: JSON.stringify(next) }).catch(() => {})
    }
    if (path === '/api/assets/dates' && method === 'POST') {
      const b = body as { assetIds: string[]; mode: string; days?: number; hours?: number; minutes?: number; timeZone?: string; keep?: 'wall' | 'instant'; takenAt?: { local: string; timeZone?: string } }
      const edit: DateEdit =
        b.mode === 'set' ? { mode: 'set', local: b.takenAt!.local, timeZone: b.takenAt!.timeZone ?? null }
        : b.mode === 'shift' ? { mode: 'shift', days: b.days ?? 0, hours: b.hours ?? 0, minutes: b.minutes ?? 0 }
        : b.mode === 'zone' ? { mode: 'zone', timeZone: b.timeZone!, keep: b.keep! }
        : { mode: 'revert' }
      let count = 0
      const skipped: Array<{ id: string; reason: string }> = []
      for (const id of b.assetIds) {
        const r = m.rows.find((x) => x.id === id)
        const next = r ? redate(r, edit) : null
        if (!r || !next) {
          skipped.push({ id, reason: r ? 'no_date' : 'not_found' })
          continue
        }
        m.rows[m.rows.indexOf(r)] = next
        touch(id)
        count++
      }
      return json(route, 200, { count, skipped, syncToken: String(m.seq) })
    }
    const media = /^\/api\/assets\/([^/]+)\/(thumb|thumb_s|thumb_m|preview|original)$/.exec(path)
    if (media) {
      if (media[2]!.startsWith('thumb')) {
        m.thumbs.push(media[1]!)
        m.thumbVariants.push(media[2]!)
      }
      if (media[2] === 'original' && url.searchParams.get('download') === '1') {
        // An attachment, as the server sends it: the browser saves it and the page stays.
        const row = m.rows.find((r) => r.id === media[1])
        return route
          .fulfill({
            status: 200,
            contentType: 'image/png',
            headers: { 'content-disposition': `attachment; filename="${row?.fileName ?? 'photo.png'}"` },
            body: PNG,
          })
          .catch(() => {})
      }
      const body = (media[2] === 'preview' && m.previews.get(media[1]!)) || PNG
      return route
        .fulfill({ status: 200, contentType: 'image/png', headers: { 'cache-control': 'private, max-age=31536000, immutable' }, body })
        .catch(() => {})
    }
    // Deep zoom (OP-039, server/README.md "Deep zoom"): the manifest of a row with a `tiles` variant, and its tiles.
    const manifest = /^\/api\/assets\/([^/]+)\/tiles\/manifest$/.exec(path)
    if (manifest) {
      const r = m.rows.find((x) => x.id === manifest[1])
      const version = (r?.variants as Record<string, string> | undefined)?.tiles
      if (!r || !version) return json(route, 404, { detail: { code: 'not_found', message: 'No such file.' } })
      return json(route, 200, tileManifest(r.id, Number(r.width), Number(r.height), version))
    }
    const tile = /^\/api\/assets\/([^/]+)\/tiles\/(\d+)\/(\d+)_(\d+)$/.exec(path)
    if (tile) {
      m.tileRequests.push(`${tile[2]}/${tile[3]}_${tile[4]}`)
      tileInflight++
      m.tileMaxInflight = Math.max(m.tileMaxInflight, tileInflight)
      if (m.tileDelayMs) await new Promise((resolve) => setTimeout(resolve, m.tileDelayMs))
      tileInflight--
      return route
        .fulfill({ status: 200, contentType: 'image/png', headers: { 'cache-control': 'private, max-age=31536000, immutable' }, body: PNG })
        .catch(() => {})
    }
    const detail = /^\/api\/assets\/([^/]+)$/.exec(path)
    if (detail && method === 'GET') {
      const r = [...m.rows, ...(m.sharedRows?.() ?? [])].find((x) => x.id === detail[1])
      if (!r) return json(route, 404, { detail: { code: 'not_found', message: 'No such file.' } })
      const variants = Object.fromEntries(
        Object.entries(r.variants as Record<string, string>).map(([name, version]) => [name, { etag: `"${version}"`, size: 1000, mime: 'image/webp', version }]),
      )
      return json(route, 200, {
        id: r.id,
        fileName: r.fileName,
        mime: r.mime,
        kind: r.kind,
        isRaw: r.isRaw,
        pairedWith: null,
        bytes: m.bytesPerPhoto.original,
        width: r.width,
        height: r.height,
        durationMs: r.durationMs,
        previewStatus: r.previewStatus,
        previewError: r.previewError,
        previewSource: 'image',
        variants,
        row: r,
        thumbs: [],
        metadata: null,
        albums: m.albums.filter((a) => a.members.has(r.id)).map((a) => ({ id: a.id, name: a.name })),
        ...m.details.get(r.id),
      })
    }
    const fav = /^\/api\/assets\/([^/]+)\/favorite$/.exec(path)
    if (fav) {
      const r = m.rows.find((x) => x.id === fav[1])
      if (!r) return json(route, 404, { detail: { code: 'not_found', message: 'Not found.' } })
      r.favorite = method === 'PUT'
      r.rev += 1
      touch(r.id)
      return json(route, 200, r)
    }
    if (path === '/api/albums' && method === 'GET') return json(route, 200, m.albums.map((a) => albumOut(m, a)))
    if (path === '/api/albums' && method === 'POST') {
      const b = body as { name: string; assetIds?: string[] }
      const existing = m.albums.find((a) => a.name === b.name)
      const a = existing ?? { id: `al${m.albums.length + 1}`, name: b.name, members: new Set<string>() }
      for (const id of b.assetIds ?? []) a.members.add(id)
      if (!existing) m.albums.push(a)
      return json(route, 201, albumOut(m, a))
    }
    if (path === '/api/assets/trash' && method === 'POST') {
      const ids = (body as { assetIds: string[] }).assetIds
      for (const r of m.rows) if (ids.includes(r.id)) m.trashed.push(r)
      m.rows = m.rows.filter((r) => !ids.includes(r.id))
      for (const id of ids) touch(id)
      return json(route, 200, { count: ids.length })
    }
    if (path === '/api/assets/restore' && method === 'POST') {
      const ids = (body as { assetIds: string[] }).assetIds
      const back = m.trashed.filter((r) => ids.includes(r.id))
      m.trashed = m.trashed.filter((r) => !ids.includes(r.id))
      for (const r of back) {
        r.rev += 1
        m.rows.push(r)
        touch(r.id)
      }
      return json(route, 200, { count: back.length })
    }
    if (path === '/api/trash' && method === 'GET') {
      const newest = [...m.trashed].reverse()
      const limit = Number(url.searchParams.get('limit') ?? 100)
      const cursor = url.searchParams.get('cursor')
      const start = cursor ? newest.findIndex((r) => r.id === cursor) + 1 : 0
      const items = newest.slice(start, start + limit).map((r) => ({
        ...r,
        trashedAt: '2024-05-01T00:00:00Z',
        purgeAt: '2024-05-31T00:00:00Z',
        daysRemaining: m.daysLeft.get(r.id) ?? m.retentionDays,
      }))
      return json(route, 200, {
        items,
        nextCursor: start + limit < newest.length ? items.at(-1)!.id : null,
        total: newest.length,
        retentionDays: m.retentionDays,
      })
    }
    if (path === '/api/trash/purge' && method === 'POST') {
      const ids = (body as { assetIds: string[] }).assetIds
      const gone = m.trashed.filter((r) => ids.includes(r.id))
      m.trashed = m.trashed.filter((r) => !ids.includes(r.id))
      for (const r of gone) touch(r.id)
      return json(route, 202, { count: gone.length })
    }
    if (path === '/api/trash/empty' && method === 'POST') {
      const gone = m.trashed
      m.trashed = []
      for (const r of gone) touch(r.id)
      return json(route, 202, { count: gone.length })
    }
    if (path === '/api/storage/usage') {
      const { original, derivative } = m.bytesPerPhoto
      const files = m.rows.length + m.trashed.length
      const mine = {
        originalBytes: files * original,
        derivativeBytes: files * derivative,
        totalBytes: files * (original + derivative),
        photos: m.rows.length,
        videos: 0,
        trashItems: m.trashed.length,
        trashBytes: m.trashed.length * (original + derivative),
        objects: files * 3,
      }
      const everyone = role === 'member' ? null : { ...mine, originalBytes: mine.originalBytes * 3, derivativeBytes: mine.derivativeBytes * 3, totalBytes: mine.totalBytes * 3, libraries: 3 }
      return json(route, 200, { library: mine, server: everyone })
    }
    if (path === '/api/admin/storage') return json(route, 200, { configured: false })
    const remove = /^\/api\/albums\/([^/]+)\/assets\/remove$/.exec(path)
    if (remove) {
      const a = m.albums.find((x) => x.id === remove[1])!
      const ids = (body as { assetIds: string[] }).assetIds
      for (const id of ids) a.members.delete(id)
      return json(route, 200, { count: ids.length })
    }
    const move = /^\/api\/albums\/([^/]+)\/order$/.exec(path)
    if (move) {
      const a = m.albums.find((x) => x.id === move[1])!
      const { assetIds, beforeId } = body as { assetIds: string[]; beforeId: string | null }
      a.order = moveInOrder(albumOrder(m, a), new Set(assetIds), beforeId)
      m.seq++
      return json(route, 200, { count: assetIds.length })
    }
    const one = /^\/api\/albums\/([^/]+)$/.exec(path)
    if (one) {
      const a = m.albums.find((x) => x.id === one[1])
      if (!a) return json(route, 404, { detail: { code: 'not_found', message: 'Not found.' } })
      if (method === 'PATCH') {
        const b = body as { name?: string; coverAssetId?: string | null }
        if (b.name !== undefined) a.name = b.name
        if (b.coverAssetId !== undefined) a.coverAssetId = b.coverAssetId
        return json(route, 200, albumOut(m, a))
      }
      if (method === 'DELETE') {
        m.albums = m.albums.filter((x) => x !== a)
        return route.fulfill({ status: 204 }).catch(() => {})
      }
      return json(route, 200, albumOut(m, a))
    }
    const add = /^\/api\/albums\/([^/]+)\/assets$/.exec(path)
    if (add) {
      const a = m.albums.find((x) => x.id === add[1])!
      for (const id of (body as { assetIds: string[] }).assetIds) a.members.add(id)
      return json(route, 200, { count: 1 })
    }
    return json(route, 404, { detail: { code: 'not_found', message: 'Not found.' } })
  })
  return m
}

const CRC_TABLE = Array.from({ length: 256 }, (_, n) => {
  let c = n
  for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1
  return c >>> 0
})
const crc32 = (buf: Buffer) => {
  let c = 0xffffffff
  for (const b of buf) c = CRC_TABLE[(c ^ b) & 0xff]! ^ (c >>> 8)
  return (c ^ 0xffffffff) >>> 0
}

/** A one-colour PNG of any size (a few kilobytes even at 2048 px): a stand-in for a large preview. */
export function solidPng(width: number, height: number, rgb: [number, number, number] = [192, 136, 80]): Buffer {
  const chunk = (type: string, data: Buffer) => {
    const len = Buffer.alloc(4)
    len.writeUInt32BE(data.length)
    const body = Buffer.concat([Buffer.from(type, 'ascii'), data])
    const crc = Buffer.alloc(4)
    crc.writeUInt32BE(crc32(body))
    return Buffer.concat([len, body, crc])
  }
  const header = Buffer.alloc(13)
  header.writeUInt32BE(width, 0)
  header.writeUInt32BE(height, 4)
  header[8] = 8 // bit depth
  header[9] = 2 // truecolour
  const row = Buffer.alloc(1 + width * 3)
  for (let x = 0; x < width; x++) row.set(rgb, 1 + x * 3)
  const raw = Buffer.concat(Array.from({ length: height }, () => row))
  return Buffer.concat([Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]), chunk('IHDR', header), chunk('IDAT', deflateSync(raw)), chunk('IEND', Buffer.alloc(0))])
}

/** A Deep Zoom manifest as the server writes it: 512 px tiles, 1 px overlap, levels from one tile to full size. */
export function tileManifest(id: string, width: number, height: number, version: string) {
  const maxLevel = Math.ceil(Math.log2(Math.max(width, height)))
  const levels = []
  let minLevel = maxLevel
  for (let level = maxLevel; level >= 0; level--) {
    const f = 2 ** (maxLevel - level)
    const w = Math.ceil(width / f)
    const h = Math.ceil(height / f)
    levels.unshift({ level, width: w, height: h, columns: Math.ceil(w / 512), rows: Math.ceil(h / 512) })
    minLevel = level
    if (w <= 512 && h <= 512) break
  }
  return {
    width,
    height,
    tileSize: 512,
    overlap: 1,
    format: 'webp',
    mime: 'image/webp',
    minLevel,
    maxLevel,
    levels,
    tileCount: levels.reduce((n, l) => n + l.columns * l.rows, 0),
    version,
    source: 'image',
    tileUrl: `/api/assets/${id}/tiles/{level}/{x}_{y}?v=${version}`,
  }
}

export const library = (n: number) => Array.from({ length: n }, (_, i) => makeRow(i + 1))
export const tiles = (page: Page) => page.locator('.photo-card')
/** How many photos the grid holds (only the rows near the viewport are in the DOM). */
export const loaded = (page: Page) => page.getByRole('grid').getAttribute('data-count').then(Number)
/** Index (0 = newest) of a row id in a library of n. */
export const indexOf = (id: string, n: number) => n - nOf(id)
