import type { Page } from '@playwright/test'
import { idOf, matchesFilter, type Mock } from './libraryMock'
import { json } from './mlMock'

// The routes of server/README.md, "Tags", on top of `mockLibrary`. The tags are made up.

export type MockTag = { id: string; name: string; photos: Set<string> }

export const tagId = (n: number) => `018f0000-0000-7000-a000-${String(n).padStart(12, '0')}`

export type TagsMock = {
  tags: MockTag[]
  /** Every request that changes something, as `METHOD /path` and its body. */
  sent: Array<{ what: string; body: unknown }>
  /** Answers the next change with a 503. */
  failNext: boolean
}

/** `on` says which photos (their numbers) have each tag. */
export async function mockTags(page: Page, library: Mock, on: Record<string, number[]>): Promise<TagsMock> {
  const m: TagsMock = {
    tags: Object.entries(on).map(([name, photos], i) => ({ id: tagId(i + 1), name, photos: new Set(photos.map((n) => idOf(n))) })),
    sent: [],
    failNext: false,
  }
  let next = m.tags.length + 1
  const named = (name: string) => m.tags.find((tag) => tag.name.toLowerCase() === name.toLowerCase())
  const byName = (tags: MockTag[]) => [...tags].sort((a, b) => a.name.localeCompare(b.name))
  const of = (id: string) => byName(m.tags.filter((tag) => tag.photos.has(id)))
  for (const row of library.rows) {
    Object.defineProperty(row, 'tags', { get: () => of(row.id).map((tag) => tag.id) })
    Object.defineProperty(row, 'tagNames', { get: () => of(row.id).map((tag) => tag.name) })
  }
  library.tagsFacet = (scope, q) => {
    const left = scope.filter((r) => matchesFilter(r, q, 'tags'))
    return m.tags
      .map(({ id, name, photos }) => ({ id, name, count: left.filter((r) => photos.has(r.id)).length }))
      .filter((tag) => tag.count > 0 || q.tagIds?.includes(tag.id))
      .sort((a, b) => b.count - a.count || a.name.localeCompare(b.name))
  }

  await page.route(/\/api\/assets\/[^/]+\/tags$/, (route) => {
    const id = new URL(route.request().url()).pathname.split('/')[3]!
    return json(route, 200, { items: of(id).map(({ id, name }) => ({ id, name })) })
  })
  await page.route(/\/api\/tags(\/|$)/, (route) => {
    const request = route.request()
    const path = new URL(request.url()).pathname
    const method = request.method()
    const body = request.postDataJSON() as { assetIds: string[]; add?: string[]; remove?: string[]; name?: string; merge?: boolean } | null
    if (path === '/api/tags') return json(route, 200, { items: byName(m.tags).map(({ id, name, photos }) => ({ id, name, count: photos.size })) })
    if (path === '/api/tags/selection') {
      const items = byName(m.tags)
        .map(({ id, name, photos }) => ({ id, name, count: body!.assetIds.filter((a) => photos.has(a)).length }))
        .filter((tag) => tag.count > 0)
      return json(route, 200, { photos: body!.assetIds.length, items })
    }
    m.sent.push({ what: `${method} ${path}`, body })
    if (m.failNext) {
      m.failNext = false
      return json(route, 503, { detail: { code: 'busy', message: 'Not now.' } })
    }
    if (path === '/api/tags/apply') {
      const added = (body!.add ?? []).map((name) => {
        const tag = named(name) ?? { id: tagId(next++), name, photos: new Set<string>() }
        if (!m.tags.includes(tag)) m.tags.push(tag)
        for (const id of body!.assetIds) tag.photos.add(id)
        return { id: tag.id, name: tag.name }
      })
      for (const tag of m.tags) if (body!.remove?.includes(tag.id)) for (const id of body!.assetIds) tag.photos.delete(id)
      return json(route, 200, { count: body!.assetIds.length, added })
    }
    const tag = m.tags.find((other) => path === `/api/tags/${other.id}`)
    if (!tag) return json(route, 404, { detail: { code: 'not_found', message: 'No such tag.' } })
    if (method === 'DELETE') {
      m.tags = m.tags.filter((other) => other !== tag)
      return route.fulfill({ status: 204 }).catch(() => {})
    }
    const same = named(body!.name!)
    if (same && same !== tag) {
      if (!body!.merge) return json(route, 409, { detail: { code: 'name_taken', message: 'Another tag has this name.', tagId: same.id } })
      for (const id of tag.photos) same.photos.add(id)
      m.tags = m.tags.filter((other) => other !== tag)
      return json(route, 200, { id: same.id, name: same.name })
    }
    tag.name = body!.name!
    return json(route, 200, { id: tag.id, name: tag.name })
  })
  return m
}
