/**
 * The search by description on a page of photos (docs/design/search-and-people.md, section 8). Typing filters by name
 * at once, as ever; when the typing stops, or on Enter, the server is asked for what the text describes. The text goes in
 * the body of the request only.
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError, isApiError, postJson } from '../api/http'
import type { LibraryStore } from '../store/types'
import { filterBody, type TimelineFilter } from '../timeline/indexLoader'
import { ResultsLoader } from './results'
import { mlState } from './state'
import type { SearchAnswer } from './types'

/** Typing has stopped. */
export const SEARCH_PAUSE_MS = 900
/** A burst of taps on filters makes one request. */
const FILTER_PAUSE_MS = 150
/** Going back to a search shows what it found, without asking again, for this long. */
const KEEP_MS = 5 * 60_000
/** The server is still loading what it compares with: ask again after these, then only when told to. */
const NOT_READY_MS = [4_000, 8_000, 15_000, 30_000]
/** Too many searches in a minute: wait as long as the server says (or this), a few times, before saying so. */
const BUSY_MS = 10_000
const LONGEST_BUSY_MS = 60_000
const BUSY_TRIES = 3
const LIMIT = 200
const SIMILAR_LIMIT = 100

export type SearchAsk = { text: string } | { similarTo: string }

export type Search = {
  /** What was found; while a filter's new answer is on its way, what the last one found. */
  found: ResultsLoader | null
  /** An answer is expected: typing goes on, or the server has been asked. */
  pending: boolean
  /** The server has been asked. */
  asking: boolean
  error: ApiError | null
  /** Asks again. */
  again: () => void
}

type State = { ask: string | null; key: string | null; found: ResultsLoader | null; error: ApiError | null }

const NOTHING: SearchAnswer = { items: [], indexed: 0, total: 0, ready: true }
const NONE: State = { ask: null, key: null, found: null, error: null }

/** `ask` null: there is nothing to look for. `now`: the text was entered or the page opened with it, so it
 * is not going to change. */
export function useSearch(store: LibraryStore, ask: SearchAsk | null, filter: TimelineFilter, now: boolean): Search {
  const what = ask ? JSON.stringify(ask) : null
  const body = ask && JSON.stringify({ ...ask, filter: filterBody(filter, { sort: false }), limit: 'text' in ask ? LIMIT : SIMILAR_LIMIT })
  const [state, setState] = useState<State>(NONE)
  const [asking, setAsking] = useState(false)
  const [attempt, setAttempt] = useState(0)
  /** What was looked for last, to tell typing from the text a page opened with. */
  const last = useRef<string | null | undefined>(undefined)
  const lastAttempt = useRef(attempt)
  const fire = useRef<(() => void) | null>(null)
  const tries = useRef({ key: '', count: 0 })
  const again = useCallback(() => setAttempt((n) => n + 1), [])

  useEffect(() => {
    const before = last.current
    last.current = what
    const retry = lastAttempt.current !== attempt
    lastAttempt.current = attempt
    if (!body || !what) return
    const kept = store.foundBefore?.(body)
    if (kept && !retry && kept.answer.ready && Date.now() - kept.at < KEEP_MS) {
      setState({ ask: what, key: body, found: kept, error: null })
      return
    }
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout> | undefined
    let busy = 0
    const send = () => {
      if (fire.current !== send) return
      fire.current = null
      clearTimeout(timer)
      setAsking(true)
      request()
    }
    const request = () => {
      postJson<SearchAnswer>('/api/search', JSON.parse(body), { signal: controller.signal }).then(
        (answer) => {
          setAsking(false)
          const found = store.takeFound!(body, filter, answer)
          setState({ ask: what, key: body, found, error: null })
          if (answer.ready) return
          if (tries.current.key !== body) tries.current = { key: body, count: 0 }
          const wait = NOT_READY_MS[tries.current.count++]
          if (wait) timer = setTimeout(again, wait)
        },
        (error: unknown) => {
          if (controller.signal.aborted) return
          if (isApiError(error) && error.status === 429 && busy++ < BUSY_TRIES) {
            // The names are on screen, and it goes on by itself.
            timer = setTimeout(request, Math.min(error.retryAfterMs ?? BUSY_MS, LONGEST_BUSY_MS))
            return
          }
          setAsking(false)
          if (isApiError(error) && error.status === 404) {
            // Turned off since the page was opened: names it is.
            if (error.code !== 'not_found') return mlState.searchOff('text' in JSON.parse(what))
            // The photo to compare with, or the album, is gone. Search itself goes on.
            setState({ ask: what, key: body, found: store.takeFound!(body, filter, NOTHING), error: null })
            return
          }
          setState((s) => ({ ask: what, key: body, found: s.ask === what ? s.found : null, error: isApiError(error) ? error : new ApiError({ status: 500 }) }))
        },
      )
    }
    fire.current = send
    // A page that opens with a search, a photo to compare with and Try again have nothing to wait for.
    const typed = before !== undefined && before !== what && 'text' in JSON.parse(what)
    const filtered = before === what && !retry
    timer = setTimeout(send, typed ? SEARCH_PAUSE_MS : filtered ? FILTER_PAUSE_MS : 0)
    return () => {
      fire.current = null
      clearTimeout(timer)
      controller.abort()
      setAsking(false)
    }
    // `filter` is in `body`.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [store, what, body, attempt, again])

  // Enter: at once, unless it was asked already.
  useEffect(() => {
    if (now) fire.current?.()
  }, [now, what])

  // The connection is back.
  const offline = state.key === body && !!state.error?.network
  useEffect(() => {
    if (!offline) return
    window.addEventListener('online', again)
    return () => window.removeEventListener('online', again)
  }, [offline, again])

  if (!body) return { found: null, pending: false, asking: false, error: null, again }
  const settled = state.key === body
  return {
    found: state.ask === what ? state.found : null,
    pending: !settled || (asking && !state.found),
    asking,
    error: settled && !asking ? state.error : null,
    again,
  }
}
