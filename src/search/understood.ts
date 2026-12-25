/**
 * What became of the last search texts (`understand.ts`): which filters were words, so that each can be words again.
 * In memory only. This is the small part that the filter bar needs; the rest loads when the search box is used.
 */
import { useSyncExternalStore } from 'react'

export type Understood = {
  /** The words as typed, by the key of their filter's chip (`chipsOf`). */
  words: ReadonlyMap<string, string>
  /** The search text with the words of a filter back in it. They stay text from then on. */
  back: (key: string, text: string) => string
}

const NOTHING: Understood = { words: new Map(), back: (_, text) => text }

let state = NOTHING
const listeners = new Set<() => void>()

export const understood = {
  get: () => state,
  subscribe(listener: () => void) {
    listeners.add(listener)
    return () => void listeners.delete(listener)
  },
  set(next: Understood) {
    state = next
    for (const listener of [...listeners]) listener()
  },
  /** The user signed out. */
  forget: () => understood.set(NOTHING),
}

export const useUnderstood = (): Understood => useSyncExternalStore(understood.subscribe, understood.get)
