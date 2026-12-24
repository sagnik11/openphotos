import type { Page } from '@playwright/test'
import type { Suggestion } from '../src/people/types'
import { idOf, matchesFilter, solidPng, type Mock, type Row } from './libraryMock'
import { json } from './mlMock'

// The routes of docs/design/search-and-people.md, section 7.3, on top of `mockLibrary` and `mockMl`. The people are made
// up, and the picture of a face is one flat colour.

export type MockFace = { id: string; assetId: string; person: string | null; box: [number, number, number, number] }
export type MockPerson = { id: string; name: string | null; hidden: boolean; coverFaceId: string | null }

export const personId = (n: number) => `018f0000-0000-7000-8000-${String(n).padStart(12, '0')}`
export const faceId = (person: number, photo: number) => `018f0000-0000-7000-9000-${String(person * 1000 + photo).padStart(12, '0')}`

export type PeopleMock = {
  people: MockPerson[]
  faces: MockFace[]
  suggestions: Suggestion[]
  /** Every request that changes something, as `METHOD /path` and its body. */
  sent: Array<{ what: string; body: unknown }>
  /** Requests for the faces of a photo. */
  photosAsked: string[]
  /** Answers the next change with a 503. */
  failNext: boolean
  person: (n: number) => MockPerson & { count: number }
}

const BOXES: MockFace['box'][] = [
  [0.1, 0.2, 0.2, 0.3],
  [0.6, 0.25, 0.15, 0.25],
]

/** `who[n]` are the photos (their numbers) person n+1 is in; `names` their names. */
export async function mockPeople(page: Page, library: Mock, who: number[][], names: Array<string | null>): Promise<PeopleMock> {
  const out = (p: MockPerson) => ({ ...p, count: new Set(m.faces.filter((f) => f.person === p.id).map((f) => f.assetId)).size })
  const m: PeopleMock = {
    people: who.map((photos, i) => ({ id: personId(i + 1), name: names[i] ?? null, hidden: false, coverFaceId: photos.length ? faceId(i + 1, photos[0]!) : null })),
    faces: who.flatMap((photos, i) => photos.map((n) => ({ id: faceId(i + 1, n), assetId: idOf(n), person: personId(i + 1), box: BOXES[i % 2]! }))),
    suggestions: [],
    sent: [],
    photosAsked: [],
    failNext: false,
    person: (n) => out(m.people.find((p) => p.id === personId(n))!),
  }
  const listed = (hidden: boolean) =>
    m.people
      .map(out)
      .filter((p) => p.hidden === hidden && (p.name !== null || p.count >= 3))
      .sort((a, b) => Number(b.name !== null) - Number(a.name !== null) || b.count - a.count)
  for (const row of library.rows) {
    Object.defineProperty(row, 'people', { get: () => m.faces.filter((f) => f.assetId === row.id && f.person).map((f) => f.person) })
  }
  library.peopleFacet = (scope, q) => {
    const left: Row[] = scope.filter((r) => matchesFilter(r, q, 'people'))
    return listed(false).map((p) => ({ id: p.id, name: p.name, coverFaceId: p.coverFaceId, count: left.filter((r) => (r.people as string[]).includes(p.id)).length }))
  }
  let before: Pick<PeopleMock, 'people' | 'faces'> | null = null

  await page.route(/\/api\/faces\/[^/]+\/picture$/, (route) => route.fulfill({ status: 200, contentType: 'image/png', body: solidPng(64, 64) }).catch(() => {}))
  await page.route(/\/api\/assets\/[^/]+\/faces$/, (route) => {
    const id = new URL(route.request().url()).pathname.split('/')[3]!
    m.photosAsked.push(id)
    const items = m.faces
      .filter((f) => f.assetId === id)
      .map((f) => {
        const p = m.people.find((x) => x.id === f.person && !x.hidden)
        return { id: f.id, box: f.box, person: p ? { id: p.id, name: p.name } : null }
      })
    return json(route, 200, { items })
  })
  await page.route(/\/api\/(people|faces)(\/|\?|$)/, (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const path = url.pathname
    const method = request.method()
    if (path.endsWith('/picture')) return route.fallback()
    const body = request.postDataJSON() as Record<string, unknown> | null
    const missing = () => json(route, 404, { detail: { code: 'not_found', message: 'Not found.' } })
    const gone = () => route.fulfill({ status: 204 }).catch(() => {})
    if (method !== 'GET') {
      m.sent.push({ what: `${method} ${path}`, body })
      if (m.failNext) {
        m.failNext = false
        return json(route, 503, { detail: { code: 'busy', message: 'Not now.' } })
      }
    }
    if (path === '/api/people') return json(route, 200, { items: listed(url.searchParams.get('hidden') === 'true') })
    if (path === '/api/people/suggestions') {
      if (method === 'GET') return json(route, 200, { items: m.suggestions })
      m.suggestions = m.suggestions.filter((s) => (s.kind === 'face' ? s.face.id !== body!.faceId : s.a.id !== body!.a || s.b.id !== body!.b))
      return json(route, 200, {})
    }
    if (path === '/api/people/merge') {
      const { targetId, sourceIds } = body as { targetId: string; sourceIds: string[] }
      before = { people: m.people.map((p) => ({ ...p })), faces: m.faces.map((f) => ({ ...f })) }
      for (const f of m.faces) if (f.person && sourceIds.includes(f.person)) f.person = targetId
      m.people = m.people.filter((p) => !sourceIds.includes(p.id))
      return json(route, 200, { undoId: 'undo-1' })
    }
    if (path === '/api/people/merge/undo') {
      if (!before) return missing()
      Object.assign(m, before)
      before = null
      return json(route, 200, {})
    }
    if (path === '/api/faces/move') {
      const { faceIds, personId: to, newPerson } = body as { faceIds: string[]; personId?: string | null; newPerson?: string | null }
      let target = to ?? null
      if (newPerson !== undefined) {
        target = personId(90 + m.people.length)
        m.people.push({ id: target, name: newPerson, hidden: false, coverFaceId: faceIds[0]! })
      }
      for (const f of m.faces) if (faceIds.includes(f.id)) f.person = target
      return json(route, 200, {})
    }
    const [, , , id, faces] = path.split('/')
    if (path.startsWith('/api/faces/')) {
      m.faces = m.faces.filter((f) => f.id !== id)
      return gone()
    }
    const person = m.people.find((p) => p.id === id)
    if (!person) return missing()
    if (faces) {
      const all = m.faces.filter((f) => f.person === id)
      const start = Number(url.searchParams.get('cursor') ?? 0)
      const items = all.slice(start, start + 6).map((f) => ({ id: f.id, assetId: f.assetId, quality: 0.9, assignedBy: 'auto' }))
      return json(route, 200, { items, nextCursor: start + 6 < all.length ? String(start + 6) : null })
    }
    if (method === 'DELETE') {
      m.people = m.people.filter((p) => p !== person)
      for (const f of m.faces) if (f.person === id) f.person = null
      return gone()
    }
    if (method === 'PATCH') {
      const same = !!body?.name && m.people.find((p) => p !== person && p.name?.toLowerCase() === String(body.name).toLowerCase())
      if (same) return json(route, 409, { detail: { code: 'name_taken', message: 'Somebody has that name.', personId: same.id } })
      Object.assign(person, body)
      return json(route, 200, out(person))
    }
    const taken = library.rows
      .filter((r) => m.faces.some((f) => f.person === id && f.assetId === r.id))
      .map((r) => r.sortKey)
      .sort()
    return json(route, 200, { ...out(person), firstTakenAt: taken[0] ?? null, lastTakenAt: taken.at(-1) ?? null })
  })
  return m
}
