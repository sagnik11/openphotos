import { createContext, useContext, useEffect, useSyncExternalStore } from 'react'
import type { UsageState, UsageStore } from './usage'

export const UsageContext = createContext<UsageStore | null>(null)

const IDLE: UsageState = { usage: null, loading: false, error: false }
const noSubscribe = () => () => {}
const idle = () => IDLE

/** The storage meter's numbers; loads them when the calling screen first appears. Not available without a server. */
export function useUsage(): UsageState & { available: boolean } {
  const store = useContext(UsageContext)
  const state = useSyncExternalStore(store ? store.subscribe : noSubscribe, store ? store.getSnapshot : idle)
  useEffect(() => store?.ensure(), [store])
  return { ...state, available: store !== null }
}
