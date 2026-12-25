import type { Page, Route } from '@playwright/test'
import type { MlAnswer, MlDeleted, MlFeature, SearchAnswer, SearchItem } from '../src/ml/types'
import type { AssetRow } from '../src/store/api'
import { matchesFilter, type FilterBody, type Mock } from './libraryMock'

// The routes of docs/design/search-and-people.md, sections 7.1 and 7.2, on top of `mockLibrary`. What a photo "shows"
// is a list of words the test gives it: a description matches strongly on the first of them and weakly on the others.

export const json = (route: Route, status: number, body?: unknown) =>
  route.fulfill({ status, contentType: 'application/json', body: body === undefined ? '' : JSON.stringify(body) }).catch(() => {})

const feature = (over: Partial<MlFeature> = {}): MlFeature => ({
  available: true,
  on: true,
  state: 'idle',
  done: 12,
  total: 12,
  failed: 0,
  costSoFarUsd: null,
  costEstimateUsd: null,
  secondsLeft: null,
  ...over,
})

export type MlMock = Required<MlAnswer> & {
  /** Bodies of `POST /api/search`, in order. */
  searches: Array<{ text?: string; similarTo?: string; filter: FilterBody; limit: number }>
  /** Every other request that changes something, as `METHOD /path` and its body. */
  sent: Array<{ what: string; body: unknown }>
  /** How often `GET /api/ml` was asked. */
  asked: number
  shows: Map<string, string[]>
  /** The text in photos, found by whole words. */
  written: Map<string, string>
  ready: boolean
  /** Holds back the answer to a search until this settles. */
  hold: (body: MlMock['searches'][number]) => Promise<void> | undefined
  /** Answers the next search with this status instead. */
  failSearch: number | 'gone' | null
  deleted: MlDeleted
}

export type MlOptions = { search?: Partial<MlFeature>; people?: Partial<MlAnswer['people']>; text?: Partial<MlFeature>; answered?: boolean; owner?: boolean }

export async function mockMl(page: Page, library: Mock, options: MlOptions = {}): Promise<MlMock> {
  // Only the owner is told what the owner's switches are.
  const on = options.owner === false ? { on: null } : {}
  const m: MlMock = {
    search: feature({ ...on, ...options.search }),
    people: { ...feature({ ...on, available: false }), onForMe: true, ...options.people },
    text: { ...feature({ ...on, available: false }), ...options.text },
    notice: { version: 1, answered: options.answered ?? true },
    searches: [],
    sent: [],
    asked: 0,
    shows: new Map(),
    written: new Map(),
    ready: true,
    hold: () => undefined,
    failSearch: null,
    deleted: { faces: 0, people: 0, pictures: 0, vectors: 0 },
  }
  const state = () => ({ search: m.search, people: m.people, text: m.text, notice: m.notice })

  await page.route('**/api/ml', (route) => {
    m.asked++
    return json(route, 200, state())
  })
  await page.route(/\/api\/ml\/.+/, (route) => {
    const request = route.request()
    const path = new URL(request.url()).pathname
    const body = request.postDataJSON() as Record<string, unknown> | null
    m.sent.push({ what: `${request.method()} ${path}`, body })
    const turn = (what: 'search' | 'people' | 'text', to: boolean) => Object.assign(m[what], { on: to, state: to ? 'indexing' : 'off' })
    if (path === '/api/ml/server') {
      if (typeof body?.search === 'boolean') turn('search', body.search)
      if (typeof body?.people === 'boolean') turn('people', body.people)
      if (typeof body?.text === 'boolean') turn('text', body.text)
      if (typeof body?.paused === 'boolean') for (const f of [m.search, m.people, m.text]) if (f.state !== 'off' && f.state !== 'idle') f.state = body.paused ? 'paused' : 'indexing'
      if (body?.continue) for (const f of [m.search, m.people, m.text]) if (f.state === 'needs_ok') f.state = 'indexing'
    }
    if (path === '/api/ml/me') Object.assign(m.people, { onForMe: body?.people, state: body?.people ? 'indexing' : 'off' })
    if (path === '/api/ml/notice') m.notice.answered = true
    if (path === '/api/ml/search/delete' || path === '/api/ml/text/delete') {
      turn(path.includes('text') ? 'text' : 'search', false)
      return json(route, 200, m.deleted)
    }
    if (path === '/api/ml/people/delete') {
      if (body?.scope === 'server') turn('people', false)
      else Object.assign(m.people, { onForMe: false, state: 'off' })
      return json(route, 200, m.deleted)
    }
    return json(route, 200, state())
  })

  await page.route(/\/api\/assets\/[^/]+\/text$/, (route) =>
    json(route, 200, { text: m.written.get(new URL(route.request().url()).pathname.split('/').at(-2)!) ?? null }),
  )

  await page.route('**/api/search', async (route) => {
    const body = route.request().postDataJSON() as MlMock['searches'][number]
    m.searches.push(body)
    await m.hold(body)
    if (m.failSearch) {
      const gone = m.failSearch === 'gone' // the photo or the album
      const status = m.failSearch === 'gone' ? 404 : m.failSearch
      m.failSearch = null
      const code = gone ? 'not_found' : status === 429 ? 'rate_limited' : status === 404 ? 'search_off' : 'busy'
      return route
        .fulfill({ status, contentType: 'application/json', headers: status === 429 ? { 'Retry-After': '1' } : {}, body: JSON.stringify({ detail: { code, message: 'Not now.' } }) })
        .catch(() => {})
    }
    const { albumId, ...filter } = body.filter
    const scope = library.rows.filter((r) => matchesFilter(r, filter) && (!albumId || library.albums.find((a) => a.id === albumId)?.members.has(r.id)))
    const item = (r: (typeof scope)[number], match: SearchItem['match']): SearchItem => ({ asset: r as unknown as AssetRow, match })
    const words = (body.similarTo ? (m.shows.get(body.similarTo) ?? []) : body.text!.toLowerCase().split(' ')).filter(Boolean)
    const named = body.text ? scope.filter((r) => r.fileName.toLowerCase().includes(body.text!.toLowerCase())) : []
    const read = scope.filter((r) => body.text && m.text.available && m.text.on !== false && !named.includes(r) && words.every((w) => m.written.get(r.id)?.toLowerCase().split(/\s+/).includes(w)))
    const seen = m.ready && m.search.available && m.search.state !== 'off'
    const rest = seen ? scope.filter((r) => !named.includes(r) && !read.includes(r) && r.id !== body.similarTo) : []
    const strong = rest.filter((r) => words.includes(m.shows.get(r.id)?.[0] ?? ''))
    const weak = rest.filter((r) => !strong.includes(r) && m.shows.get(r.id)?.some((w) => words.includes(w)))
    const answer: SearchAnswer = {
      items: [...named.map((r) => item(r, 'name')), ...read.map((r) => item(r, 'text')), ...strong.map((r) => item(r, 'strong')), ...weak.map((r) => item(r, 'weak'))].slice(0, body.limit),
      indexed: m.search.done,
      total: m.search.total,
      ready: m.ready,
    }
    return json(route, 200, answer)
  })
  return m
}
