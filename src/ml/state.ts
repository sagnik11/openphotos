/**
 * What the server says about smart search and people, for every page. It is asked for after the first pictures are on
 * screen (`LateMl`), and until then nothing of either feature shows. A server without the routes answers 404 once; it
 * is not asked again before the page is loaded anew.
 */
import { useSyncExternalStore } from 'react'
import type { MlAnswer } from './types'

/** `unknown`: not asked yet. `failed`: there was no answer. `absent`: the server has neither feature. */
export type MlState = { status: 'unknown' | 'failed' | 'absent'; answer: null } | { status: 'known'; answer: MlAnswer }

const UNKNOWN: MlState = { status: 'unknown', answer: null }

let state: MlState = UNKNOWN
const listeners = new Set<() => void>()

function set(next: MlState) {
  state = next
  for (const listener of [...listeners]) listener()
}

export const mlState = {
  get: () => state,
  subscribe(listener: () => void) {
    listeners.add(listener)
    return () => void listeners.delete(listener)
  },
  know: (answer: MlAnswer) => set({ status: 'known', answer }),
  absent: () => set({ status: 'absent', answer: null }),
  /** The server said so in another way: the search is off. People stay as they are. */
  searchOff: () => state.answer && set({ status: 'known', answer: { ...state.answer, search: { ...state.answer.search, state: 'off' } } }),
  /** What was known stays. */
  failed: () => state.status === 'unknown' && set({ status: 'failed', answer: null }),
  /** The user signed out: what the next one may see is asked for again. */
  forget: () => set(UNKNOWN),
}

export const useMl = (): MlState => useSyncExternalStore(mlState.subscribe, mlState.get)

/** Photos can be found by description. */
export const searchWorks = ({ answer }: MlState): boolean => !!answer?.search.available && answer.search.on !== false && answer.search.state !== 'off'
