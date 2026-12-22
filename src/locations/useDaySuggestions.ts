import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { REFRESH_DELAY_MS } from '../places/api'
import type { LibraryStore } from '../store/types'
import { MAX_DAYS, suggestDays, type DaySuggestion } from './api'

/** The days that come into view together are asked for together. */
const BATCH_MS = 60

export type DaySuggestions = {
  of: (day: string) => DaySuggestion | null
  /** Asks for a day once; the answer arrives through `of`. */
  want: (day: string) => void
  /** Changes when the library did: what is on screen is asked for again (the old answer stays until then). */
  generation: number
}

/** The place suggested for each day of the "No location" view (OP-047), fetched as the days scroll into view. */
export function useDaySuggestions(store: LibraryStore, enabled: boolean): DaySuggestions {
  const [known, setKnown] = useState<ReadonlyMap<string, DaySuggestion | null>>(new Map())
  const [generation, setGeneration] = useState(0)
  const asked = useRef(new Set<string>())
  const waiting = useRef(new Set<string>())
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined)

  useEffect(() => {
    if (!enabled) return
    let delay: ReturnType<typeof setTimeout> | undefined
    const stop = store.onStorageChange(() => {
      clearTimeout(delay)
      delay = setTimeout(() => {
        asked.current.clear()
        setGeneration((n) => n + 1)
      }, REFRESH_DELAY_MS)
    })
    return () => {
      stop()
      clearTimeout(delay)
    }
  }, [store, enabled])

  const want = useCallback((day: string) => {
    if (asked.current.has(day) || !/^(19|20)\d\d-/.test(day)) return // the server takes 1900 to 2099
    asked.current.add(day)
    waiting.current.add(day)
    timer.current ??= setTimeout(() => {
      timer.current = undefined
      const days = [...waiting.current]
      waiting.current.clear()
      for (let at = 0; at < days.length; at += MAX_DAYS) {
        const chunk = days.slice(at, at + MAX_DAYS)
        suggestDays(chunk).then(
          (found) =>
            setKnown((old) => {
              const next = new Map(old)
              for (const each of chunk) next.set(each, null)
              for (const each of found) next.set(each.day, each)
              return next
            }),
          // No suggestion then; "Set location…" is there all the same. Asked again when the day comes back into view.
          () => chunk.forEach((each) => asked.current.delete(each)),
        )
      }
    }, BATCH_MS)
  }, [])

  return useMemo(() => ({ of: (day) => known.get(day) ?? null, want, generation }), [known, want, generation])
}
