import { useCallback, useEffect } from 'react'
import type { LibraryStore, StorageState } from '../store/types'
import type { StorageProblem, UploadEngine, UploadSnapshot } from './engine'

/** While files wait for a bucket, how often to ask whether there is one now. */
export const STORAGE_RECHECK_MS = 15_000

const problemOf = (state: StorageState): StorageProblem | null => (state === 'connected' ? null : state)

/**
 * Tells the upload engine whether there is a bucket. The library summary says so before anything is uploaded; a refused
 * upload says so too, and the summary is then asked again so the rest of the app knows. While something is wrong the
 * question is repeated (files waiting) or asked when the tab comes back, so the queue goes on by itself once the owner
 * has connected a bucket, here or elsewhere. Returns what is wrong, if anything, and `recheck` to ask at once.
 */
export function useStorageGate(store: LibraryStore, engine: UploadEngine | null, snapshot: UploadSnapshot) {
  const state = engine ? store.storageState() : null
  const problem = snapshot.summary.storage
  const waiting = problem !== null && snapshot.summary.busy

  useEffect(() => {
    if (state !== null) engine?.setStorage(problemOf(state))
  }, [engine, state])

  const recheck = useCallback(async () => {
    const now = await store.refreshStorage()
    if (now !== null) engine?.setStorage(problemOf(now))
  }, [engine, store])

  // An upload found out before the summary did: ask once, for the counts and notices; the engine keeps waiting.
  const surprise = problem !== null && state === 'connected'
  useEffect(() => {
    if (surprise) void store.refreshStorage()
  }, [surprise, store])

  useEffect(() => {
    if (problem === null) return
    const onVisible = () => {
      if (document.visibilityState === 'visible') void recheck()
    }
    document.addEventListener('visibilitychange', onVisible)
    const timer = waiting ? setInterval(onVisible, STORAGE_RECHECK_MS) : undefined
    return () => {
      document.removeEventListener('visibilitychange', onVisible)
      clearInterval(timer)
    }
  }, [problem, waiting, recheck])

  return { problem, recheck }
}
