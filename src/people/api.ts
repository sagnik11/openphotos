/** The people routes, and the list of people that the pages share. Names and pictures stay in memory. */
import { useCallback, useEffect, useState, useSyncExternalStore } from 'react'
import { apiRequest, getJson, isApiError, postJson } from '../api/http'
import { mlState, peopleChanged } from '../ml/state'
import type { Face, FaceInPhoto, Person, PersonDetail, Suggestion } from './types'

const PATH = '/api/people'
const one = (id: string) => `${PATH}/${encodeURIComponent(id)}`

export const MAX_NAME = 200

export const getPerson = (id: string, signal?: AbortSignal) => getJson<PersonDetail>(one(id), { signal })

/** After a change went through, everything that shows people hears of it. */
async function told<T>(sent: Promise<T>): Promise<T> {
  const answer = await sent
  peopleChanged()
  return answer
}

export const patchPerson = (id: string, changes: { name?: string; hidden?: boolean; coverFaceId?: string }) =>
  told(apiRequest<Person>(one(id), { method: 'PATCH', json: changes }))
export const mergePeople = (targetId: string, sourceIds: string[]) => told(postJson<{ undoId: string }>(`${PATH}/merge`, { targetId, sourceIds }))
export const undoMerge = (undoId: string) => told(postJson<unknown>(`${PATH}/merge/undo`, { undoId }))
export const removePerson = (id: string) => told(apiRequest(one(id), { method: 'DELETE' }))

export const getFaces = (id: string, cursor: string | null, signal?: AbortSignal) =>
  getJson<{ items: Face[]; nextCursor: string | null }>(`${one(id)}/faces${cursor ? `?cursor=${encodeURIComponent(cursor)}` : ''}`, { signal })
export const getSuggestions = (signal?: AbortSignal) => getJson<{ items: Suggestion[] }>(`${PATH}/suggestions`, { signal }).then((r) => r.items)
export const answerSuggestion = (s: Suggestion, yes: boolean) =>
  told(
    postJson<unknown>(`${PATH}/suggestions`, {
      kind: s.kind,
      ...(s.kind === 'face' ? { faceId: s.face.id, personId: s.person.id } : { a: s.a.id, b: s.b.id }),
      answer: yes ? 'yes' : 'no',
    }),
  )

/** To a person, to a new one (`newPerson`, with or without a name), or with `personId: null` to nobody. */
export const moveFaces = (faceIds: string[], to: { personId: string | null } | { newPerson: string | null }) =>
  told(postJson<unknown>('/api/faces/move', { faceIds, ...to }))
export const notAFace = (id: string) => told(apiRequest(`/api/faces/${encodeURIComponent(id)}`, { method: 'DELETE' }))
export const getPhotoFaces = (assetId: string) => getJson<{ items: FaceInPhoto[] }>(`/api/assets/${encodeURIComponent(assetId)}/faces`).then((r) => r.items)

// --- The list, hidden people included ------------------------------------------------------------------------------

type List = { people: Person[] | null; status: 'loading' | 'ready' | 'failed' }

const EMPTY: List = { people: null, status: 'loading' }
let list = EMPTY
/** Counts changes and requests: an answer to an earlier request is out of date. */
let turn = 0
const listeners = new Set<() => void>()

function set(next: List) {
  list = next
  for (const listener of [...listeners]) listener()
}

const subscribe = (listener: () => void) => {
  listeners.add(listener)
  return () => void listeners.delete(listener)
}

// Signed out, or people turned off: nothing of it stays.
mlState.subscribe(() => {
  const { status, answer } = mlState.get()
  if (list === EMPTY || (status === 'known' && answer.people.available && answer.people.onForMe && answer.people.state !== 'off')) return
  turn++
  peopleChanged()
  set(EMPTY)
})

export async function reloadPeople(): Promise<void> {
  const mine = ++turn
  if (list.status === 'failed') set({ ...list, status: 'loading' })
  try {
    const [shown, hidden] = await Promise.all([false, true].map((h) => getJson<{ items: Person[] }>(`${PATH}?hidden=${h}`)))
    if (mine !== turn) return
    const seen = new Set<string>()
    set({ people: [...shown!.items, ...hidden!.items].filter((p) => !seen.has(p.id) && seen.add(p.id)), status: 'ready' })
  } catch {
    // What is there stays; without anything the page says so.
    if (mine === turn) set({ ...list, status: list.people ? 'ready' : 'failed' })
  }
}

/** Shows a change in the list before the server has answered; `reloadPeople` brings what it made of it. */
export function changeList(change: (people: Person[]) => Person[]) {
  turn++
  if (list.people) set({ ...list, people: change(list.people) })
}

export function usePeople() {
  const state = useSyncExternalStore(subscribe, () => list)
  useEffect(() => void reloadPeople(), [])
  return state
}

/** One person, from the list at once when it is there. */
export function usePerson(id: string) {
  const [state, setState] = useState<{ id: string; person: PersonDetail | null; status: 'loading' | 'ready' | 'missing' | 'failed' }>(() => {
    const known = list.people?.find((p) => p.id === id) ?? null
    return { id, person: known, status: known ? 'ready' : 'loading' }
  })
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    const abort = new AbortController()
    getPerson(id, abort.signal).then(
      (person) => setState({ id, person, status: 'ready' }),
      (error: unknown) => {
        if (abort.signal.aborted) return
        const missing = isApiError(error) && (error.status === 404 || error.status === 422)
        setState((s) => (missing ? { id, person: null, status: 'missing' } : s.person ? s : { ...s, status: 'failed' }))
      },
    )
    return () => abort.abort()
  }, [id, attempt])
  const reload = useCallback(() => {
    setState((s) => (s.person ? s : { ...s, status: 'loading' }))
    setAttempt((n) => n + 1)
  }, [])
  const change = useCallback((over: Partial<Person>) => setState((s) => ({ ...s, person: s.person && { ...s.person, ...over } })), [])
  return { ...state, reload, change }
}
