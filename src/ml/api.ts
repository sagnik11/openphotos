/** The routes of docs/design/search-and-people.md, section 7.1. Every answer lands in `mlState`. */
import { useEffect, useRef } from 'react'
import { apiRequest, getJson, isApiError, postJson } from '../api/http'
import { mlState } from './state'
import type { MlAnswer, MlDeleted, MlWork } from './types'

const PATH = '/api/ml'

const isAnswer = (value: unknown): value is MlAnswer => typeof value === 'object' && value !== null && 'search' in value && 'people' in value

/** Counts the changes made here: an answer that was asked for before one of them is out of date. */
let changes = 0
let asking: Promise<void> | null = null

/** Asks how things are. Rejects when there was no answer; a 404 is one. */
export function refreshMl(): Promise<void> {
  asking ??= ask().finally(() => {
    asking = null
  })
  return asking
}

async function ask(): Promise<void> {
  const before = changes
  try {
    const answer = await getJson<unknown>(PATH)
    if (before !== changes) return ask()
    if (isAnswer(answer)) mlState.know(answer)
    else mlState.absent()
  } catch (error) {
    if (!isApiError(error) || error.status !== 404) throw error
    mlState.absent()
  }
}

/**
 * Sends a change that shows at once (`shown`); a refusal puts back what was there and rejects. The answer is the new
 * state, or else that is asked for.
 */
async function change(send: () => Promise<unknown>, shown: (answer: MlAnswer) => MlAnswer) {
  const { answer } = mlState.get()
  changes++
  if (answer) mlState.know(shown(answer))
  try {
    const said = await send()
    changes++
    if (isAnswer(said)) mlState.know(said)
    else await refreshMl().catch(() => {})
  } catch (error) {
    if (answer) mlState.know(answer)
    // The operator switched the feature off: it is not there any more.
    if (isApiError(error) && error.status === 404) void refreshMl().catch(() => {})
    throw error
  }
}

const put = (path: string, json: unknown) => apiRequest<unknown>(path, { method: 'PUT', json }).then((r) => r.data)

export type ServerChange = { search?: boolean; people?: boolean; text?: boolean; paused?: boolean; continue?: MlWhat }

/** Until the server has said more: that it is off, or no longer. */
const stateAfter = (on: boolean): MlWork => (on ? 'waiting' : 'off')

/** The owner's switches. */
export const changeServer = (body: ServerChange) =>
  change(
    () => put(`${PATH}/server`, body),
    (a) => ({
      ...a,
      ...(body.search !== undefined && { search: { ...a.search, on: body.search, state: stateAfter(body.search) } }),
      ...(body.people !== undefined && { people: { ...a.people, on: body.people, state: stateAfter(body.people) } }),
      ...(body.text !== undefined && a.text && { text: { ...a.text, on: body.text, state: stateAfter(body.text) } }),
    }),
  )

/** The user's own switch, for people in their library. */
export const changeMine = (people: boolean) =>
  change(
    () => put(`${PATH}/me`, { people }),
    (a) => ({ ...a, people: { ...a.people, onForMe: people, state: stateAfter(people) } }),
  )

export const answerNotice = (version: number) =>
  change(
    () => postJson(`${PATH}/notice`, { version }),
    (a) => ({ ...a, notice: { ...a.notice, answered: true } }),
  )

export type DeleteScope = 'me' | 'server'
/** What can be turned off and deleted on its own. */
export type MlWhat = 'search' | 'people' | 'text'

/** The words in the user's own photo, a line each. Null: there are none, or nobody has looked yet. */
export const getPhotoText = (assetId: string, signal?: AbortSignal) =>
  getJson<{ text: string | null }>(`/api/assets/${encodeURIComponent(assetId)}/text`, { signal }).then((r) => r.text)

/** Deletes everything a feature stored, and turns it off at that level. */
export async function deleteStored(what: MlWhat, scope: DeleteScope): Promise<MlDeleted> {
  const deleted = await postJson<MlDeleted>(`${PATH}/${what}/delete`, what === 'people' ? { scope } : undefined)
  changes++
  await refreshMl().catch(() => {})
  return deleted
}

const MOVING: readonly MlWork[] = ['waiting', 'preparing', 'indexing']
const LONGEST_WAIT_MS = 120_000

/**
 * Keeps the progress on screen current while the server works and the tab is looked at. With `idleMs` it also finds out
 * that the server has begun: that slowly while there is nothing to do, and at once when the tab is looked at again and
 * when the files that were sent here (`uploading`) are through.
 */
export function useMlProgress(everyMs: number, idleMs: number | null = null, uploading = false) {
  const sending = useRef(uploading)
  useEffect(() => {
    const through = sending.current && !uploading
    sending.current = uploading
    if (through && idleMs !== null && mlState.get().answer) refreshMl().catch(() => {})
  }, [uploading, idleMs])

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined
    let stopped = false
    let wait = everyMs
    let asked = Date.now()
    const next = () => {
      if (!stopped) timer = setTimeout(look, wait)
    }
    const look = () => {
      const { answer } = mlState.get()
      const states = answer ? [answer.search, answer.people, answer.text].filter((f) => !!f?.available).map((f) => f!.state) : []
      const due = states.some((s) => MOVING.includes(s)) || (idleMs !== null && states.includes('idle') && Date.now() - asked >= idleMs)
      if (!due || document.visibilityState === 'hidden') return next()
      asked = Date.now()
      refreshMl().then(
        () => {
          wait = everyMs
          next()
        },
        () => {
          // The connection is gone: less and less often.
          wait = Math.min(wait * 2, LONGEST_WAIT_MS)
          next()
        },
      )
    }
    const seen = () => {
      if (document.visibilityState === 'hidden' || !mlState.get().answer) return
      asked = Date.now()
      refreshMl().catch(() => {})
    }
    next()
    if (idleMs !== null) document.addEventListener('visibilitychange', seen)
    return () => {
      stopped = true
      clearTimeout(timer)
      document.removeEventListener('visibilitychange', seen)
    }
  }, [everyMs, idleMs])
}
