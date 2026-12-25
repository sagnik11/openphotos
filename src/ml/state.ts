/**
 * What the server says about smart search, people and text in photos, for every page. It is asked for after the first pictures are on
 * screen (`LateMl`), and until then nothing of either feature shows. A server without the routes answers 404 once; it
 * is not asked again before the page is loaded anew.
 */
import { useSyncExternalStore } from 'react'
import type { MlAnswer, MlFeature } from './types'

/** `unknown`: not asked yet. `failed`: there was no answer. `absent`: the server has none of it. */
export type MlState = { status: 'unknown' | 'failed' | 'absent'; answer: null } | { status: 'known'; answer: MlAnswer }

const UNKNOWN: MlState = { status: 'unknown', answer: null }

let state: MlState = UNKNOWN
const listeners = new Set<() => void>()

/**
 * Whether people were there the last time, so that their place in the navigation and the filters is there from the
 * start and nothing moves when the server has answered. Only that they were, nothing about them.
 */
const PEOPLE_KEY = 'openphotos.people'

function seenPeople(): boolean {
  try {
    return localStorage.getItem(PEOPLE_KEY) === '1'
  } catch {
    return false
  }
}

function set(next: MlState) {
  state = next
  try {
    if (peopleWork(next)) localStorage.setItem(PEOPLE_KEY, '1')
    else if (next.status !== 'failed') localStorage.removeItem(PEOPLE_KEY)
  } catch {
    // Storage blocked: they appear once the server has answered.
  }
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
  /** The server said so in another way. `text`: it would not look for a text either. People stay as they are. */
  searchOff: (withText: boolean) => {
    if (!state.answer) return
    const { search, text, ...rest } = state.answer
    set({ status: 'known', answer: { ...rest, search: { ...search, state: 'off' }, ...(text && { text: withText ? { ...text, state: 'off' } : text }) } })
  },
  /** What was known stays. */
  failed: () => state.status === 'unknown' && set({ status: 'failed', answer: null }),
  /** The user signed out: what the next one may see is asked for again. */
  forget: () => set(UNKNOWN),
}

export const useMl = (): MlState => useSyncExternalStore(mlState.subscribe, mlState.get)

/** People are shown to this user. */
export const peopleWork = ({ answer }: MlState): boolean =>
  !!answer?.people.available && answer.people.on !== false && answer.people.onForMe && answer.people.state !== 'off'

/** Whether to show the way to people: what the server says, and until it does, what it said the last time. */
export const usePeopleShown = (): boolean => {
  const ml = useMl()
  return ml.answer || ml.status === 'absent' ? peopleWork(ml) : seenPeople()
}

const peopleListeners = new Set<() => void>()
/** Something about people was changed here: who is in a photo, or a list filtered by people, may be another now. */
export const onPeopleChanged = (listener: () => void) => {
  peopleListeners.add(listener)
  return () => void peopleListeners.delete(listener)
}
export const peopleChanged = () => peopleListeners.forEach((listener) => listener())

const works = (feature: MlFeature | undefined): boolean => !!feature?.available && feature.on !== false && feature.state !== 'off'

/** Photos can be found by description. */
export const searchWorks = ({ answer }: MlState): boolean => works(answer?.search)

/** The text in the user's photos is read, and can be found. */
export const textWorks = ({ answer }: MlState): boolean => works(answer?.text)
