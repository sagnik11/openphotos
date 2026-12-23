import { createContext, useContext, useEffect, useSyncExternalStore } from 'react'
import { afterFirstPictures } from '../grid/firstPictures'
import type { UsageState, UsageStore } from './usage'

export const UsageContext = createContext<UsageStore | null>(null)

const IDLE: UsageState = { usage: null, loading: false, error: false }
const noSubscribe = () => () => {}
const idle = () => IDLE

/**
 * The storage meter's numbers; loads them when the calling screen first appears, or with `late` once the first pictures
 * are there. Not available without a server.
 */
export function useUsage({ late = false } = {}): UsageState & { available: boolean } {
  const store = useContext(UsageContext)
  const state = useSyncExternalStore(store ? store.subscribe : noSubscribe, store ? store.getSnapshot : idle)
  useEffect(() => {
    if (!store) return
    if (late) return afterFirstPictures(() => store.ensure())
    store.ensure()
  }, [store, late])
  return { ...state, available: store !== null }
}
