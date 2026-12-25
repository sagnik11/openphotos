/**
 * The user's tags (server/README.md, "Tags"), shared by everything that lists or completes them, and the word that
 * they changed. In the app from the start, for the library to hear of changes; the rest of tags loads when it is used.
 */
import { useEffect, useSyncExternalStore } from 'react'
import { getJson } from '../api/http'

export type TagRef = { id: string; name: string }
export type Tag = TagRef & { count: number }

type List = { tags: Tag[] | null; status: 'loading' | 'ready' | 'failed' }

const EMPTY: List = { tags: null, status: 'loading' }
let list = EMPTY
/** Counts requests: an answer to an earlier one is out of date. */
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

export async function reloadTags(): Promise<void> {
  const mine = ++turn
  if (list.status === 'failed') set({ ...list, status: 'loading' })
  try {
    const { items } = await getJson<{ items: Tag[] }>('/api/tags')
    if (mine === turn) set({ tags: items, status: 'ready' })
  } catch {
    // What is there stays; without anything the page says so.
    if (mine === turn) set({ ...list, status: list.tags ? 'ready' : 'failed' })
  }
}

/** The user signed out: nothing of it stays. */
export function forgetTags() {
  turn++
  set(EMPTY)
}

/** All tags, by name. They are asked for when `wanted` becomes true. */
export function useTags(wanted = true): List {
  const state = useSyncExternalStore(subscribe, () => list)
  useEffect(() => {
    if (wanted) void reloadTags()
  }, [wanted])
  return state
}

const changeListeners = new Set<() => void>()
/** A tag was changed here, or put on photos or taken off: a list filtered by tags may be another now. */
export const onTagsChanged = (listener: () => void) => {
  changeListeners.add(listener)
  return () => void changeListeners.delete(listener)
}
export function tagsChanged() {
  if (list.tags) void reloadTags()
  for (const listener of [...changeListeners]) listener()
}
