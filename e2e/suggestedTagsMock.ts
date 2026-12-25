import type { Page } from '@playwright/test'
import type { SuggestedState } from '../src/tags/suggested'
import { json } from './mlMock'
import { tagId, type MockTag, type TagsMock } from './tagsMock'

// The routes of server/README.md, "Suggested tags", on top of `mockTags`: call it after that one, so that its routes are
// asked first. What smart search "sees" is a list of photo ids for each word.

export type SuggestedMock = {
  sees: Record<string, string[]>
  refused: Set<string>
  off: Set<string>
  state: SuggestedState
  /** Every answer and switch, as `METHOD /path` and its body. */
  sent: Array<{ what: string; body: unknown }>
  /** Answers the next change with a 503. */
  failNext: boolean
}

const NAMES: Record<string, string> = { sea: 'Sea', dog: 'Dog', snow: 'Snow' }

export async function mockSuggested(page: Page, tags: TagsMock, sees: Record<string, string[]>): Promise<SuggestedMock> {
  const m: SuggestedMock = { sees, refused: new Set(), off: new Set(), state: 'ready', sent: [], failNext: false }
  const tagOf = (word: string): MockTag | undefined => tags.tags.find((tag) => tag.name.toLowerCase() === word)
  const out = (word: string) => {
    const tag = tagOf(word)
    return { word, name: NAMES[word], tag: tag ? { id: tag.id, name: tag.name } : null }
  }
  const left = (word: string) => (m.off.has(word) ? [] : m.sees[word]!.filter((id) => !m.refused.has(`${id} ${word}`) && !tagOf(word)?.photos.has(id)))
  const words = Object.keys(sees)

  await page.route(/\/api\/assets\/[^/]+\/suggested-tags$/, (route) => {
    const id = new URL(route.request().url()).pathname.split('/')[3]!
    return json(route, 200, { items: m.state === 'off' ? [] : words.filter((word) => left(word).includes(id)).map(out) })
  })
  await page.route(/\/api\/tags\/suggested(\/|$)/, (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const word = url.pathname.split('/')[4]
    if (!word) {
      const items = words.map((one) => ({ ...out(one), count: left(one).length })).filter((item) => item.count > 0)
      return json(route, 200, { state: m.state, items: items.sort((a, b) => b.count - a.count), off: [...m.off].map(out) })
    }
    if (!m.sees[word]) return json(route, 404, { detail: { code: 'not_found', message: 'No such word.' } })
    if (request.method() === 'GET') {
      const ids = left(word)
      return json(route, 200, { ...out(word), state: m.state, count: ids.length, assetIds: ids.slice(0, Number(url.searchParams.get('limit'))) })
    }
    const body = request.postDataJSON() as { yes: string[]; no: string[]; name: string; off: boolean }
    m.sent.push({ what: `${request.method()} ${url.pathname}`, body })
    if (m.failNext) {
      m.failNext = false
      return json(route, 503, { detail: { code: 'busy', message: 'Not now.' } })
    }
    if (request.method() === 'PUT') {
      m.off[body.off ? 'add' : 'delete'](word)
      return route.fulfill({ status: 204 }).catch(() => {})
    }
    for (const id of body.no) m.refused.add(`${id} ${word}`)
    let tag = tagOf(word)
    if (body.yes.length && !tag) tags.tags.push((tag = { id: tagId(50 + tags.tags.length), name: body.name, photos: new Set() }))
    for (const id of body.yes) tag!.photos.add(id)
    return json(route, 200, { count: body.yes.length, tag: body.yes.length ? { id: tag!.id, name: tag!.name } : null })
  })
  return m
}
