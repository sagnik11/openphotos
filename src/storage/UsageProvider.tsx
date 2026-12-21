import { useEffect, useMemo, type ReactNode } from 'react'
import type { LibraryStore } from '../store/types'
import { FOCUS_MIN_MS, UsageStore } from './usage'
import { UsageContext } from './useUsage'

/**
 * Provides the storage meter to the screens of a server library and keeps it fresh without polling: it refreshes when
 * the tab regains focus and when the library store says bytes may have changed. Without a server there is none.
 */
export function UsageProvider({ store, children }: { store: LibraryStore; children: ReactNode }) {
  const usage = useMemo(() => (store.mode === 'server' ? new UsageStore() : null), [store])
  useEffect(() => {
    if (!usage) return
    const onWake = () => {
      if (document.visibilityState !== 'hidden') usage.refresh(FOCUS_MIN_MS)
    }
    document.addEventListener('visibilitychange', onWake)
    window.addEventListener('focus', onWake)
    const off = store.onStorageChange(() => usage.invalidate())
    return () => {
      document.removeEventListener('visibilitychange', onWake)
      window.removeEventListener('focus', onWake)
      off()
      usage.cancel()
    }
  }, [store, usage])
  return <UsageContext.Provider value={usage}>{children}</UsageContext.Provider>
}
