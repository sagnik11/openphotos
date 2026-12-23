import { useState } from 'react'
import { previewOf } from './format'
import type { TimelineSnapshot } from './snapshot'

/** How far the server is with the photos it is making previews for: `done` of `total` since it last had none. */
export type ProcessingBatch = { done: number; total: number }

const NONE: ReadonlySet<string> = new Set()

/** The ids in the list that have no preview yet and will get one. */
export function pendingIds(snapshot: TimelineSnapshot): ReadonlySet<string> {
  let ids: Set<string> | null = null
  for (let i = 0; i < snapshot.count; i++) {
    if (previewOf(snapshot.flags[i]) === 'pending') (ids ??= new Set()).add(snapshot.idAt(i))
  }
  return ids ?? NONE
}

/** The batch after a change of the list: photos that join it while it runs count too, and it ends when none is left. */
export function nextBatch(batch: ReadonlySet<string>, pending: ReadonlySet<string>): ReadonlySet<string> {
  if (pending.size === 0) return NONE
  return new Set([...batch, ...pending])
}

type State = { snapshot: TimelineSnapshot | null; source: unknown; pending: ReadonlySet<string>; batch: ReadonlySet<string> }

/**
 * The photos of a list that are still processing, as one count; null when there are none. It comes from the timeline
 * index, which the change feed keeps up to date. `source` is the list: another one starts its own count.
 */
export function useProcessingBatch(snapshot: TimelineSnapshot, source: unknown): ProcessingBatch | null {
  const [state, setState] = useState<State>({ snapshot: null, source, pending: NONE, batch: NONE })
  let now = state
  if (state.snapshot !== snapshot || state.source !== source) {
    const pending = pendingIds(snapshot)
    now = { snapshot, source, pending, batch: nextBatch(state.source === source ? state.batch : NONE, pending) }
    setState(now)
  }
  return now.pending.size === 0 ? null : { done: now.batch.size - now.pending.size, total: now.batch.size }
}
