/**
 * The library of the page that opens, asked for while `/api/me` and the key state are still on their way: they take
 * about a second, and so does the index.
 *
 * Nobody may see the answers before the bootstrap has let this user in. So they belong to the bootstrap until then
 * (`keep`), and it drops them (`drop`) on any other outcome: the requests end, and nothing is stored. The library
 * that opens next takes them once, if it is the same user's and shows the same list; otherwise it asks as usual.
 */
import { DEFAULT_SORT, parseFilters, toServerFilter } from '../filters/model'
import { fetchIndex, filterBody, type IndexAnswer, type TimelineFilter } from '../timeline/indexLoader'
import { fetchFirstRows, type AssetPage } from './api'

export type EarlyAnswers = { index: Promise<IndexAnswer>; rows: Promise<AssetPage> }

export type EarlyLibrary = {
  /** The user is signed in and the keys are ready: the library that opens may have the answers. */
  keep: () => void
  drop: () => void
}

/** The library opens in the same moment as `keep`: answers that nobody has taken by then are not wanted. */
export const TAKE_WITHIN_MS = 5_000

type Kept = EarlyAnswers & { userId: string; list: string; timer: ReturnType<typeof setTimeout>; abort: AbortController }
let kept: Kept | null = null

const listOf = (filter: TimelineFilter) => JSON.stringify(filterBody(filter))

/** The list that Photos or Favorites shows at this address; null for every other page. */
export function startFilter({ pathname, search }: { pathname: string; search: string }): TimelineFilter | null {
  if (pathname !== '/' && pathname !== '/favorites') return null
  const { state } = parseFilters(new URLSearchParams(search))
  return {
    ...toServerFilter(state),
    favorite: pathname === '/favorites',
    q: state.q,
    sort: state.sort === 'album' ? DEFAULT_SORT : state.sort,
  }
}

/** Asks for the index and the first rows of the page at `at`. Null when that page has no timeline. */
export function askEarly(userId: string, at: { pathname: string; search: string }): EarlyLibrary | null {
  const filter = startFilter(at)
  if (!filter) return null
  const abort = new AbortController()
  // A 401 or a 409 is not news: the bootstrap finds out by itself.
  const options = { signal: abort.signal, emit: false }
  const answers: EarlyAnswers = { index: fetchIndex(filter, null, options), rows: fetchFirstRows(filter, options) }
  answers.index.catch(() => {})
  answers.rows.catch(() => {})
  return {
    keep() {
      forgetEarly()
      kept = { ...answers, userId, list: listOf(filter), timer: setTimeout(forgetEarly, TAKE_WITHIN_MS), abort }
    },
    drop: () => abort.abort(),
  }
}

/** The answers for this user's list, once. Null when there are none; those for another user or list are dropped. */
export function takeEarly(userId: string, filter: TimelineFilter): EarlyAnswers | null {
  if (!kept) return null
  if (kept.userId !== userId || kept.list !== listOf(filter)) {
    forgetEarly()
    return null
  }
  const { index, rows, timer } = kept
  clearTimeout(timer)
  kept = null
  return { index, rows }
}

/** Nobody is in the library any more (signed out, or its keys are not ready). */
export function forgetEarly() {
  if (!kept) return
  clearTimeout(kept.timer)
  kept.abort.abort()
  kept = null
}
