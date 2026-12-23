import { useEffect, useMemo, useSyncExternalStore } from 'react'
import { createLibraryApi } from './api'
import { takeEarly } from './early'
import { LocalLibraryStore } from './library'
import { ServerLibraryStore } from './server'
import type { LibraryStore } from './types'

/**
 * Picks the library at startup: a signed-in user of a ready server gets the server's library; everyone else
 * (no server, signed out, still probing) the browser-only library, which behaves exactly as in 0.1.0.
 * `make` replaces the construction (tests).
 */
export function useLibraryStore(
  serverUser: string | null,
  make: (serverUser: string | null) => LibraryStore = defaultStore,
): { store: LibraryStore; version: number } {
  // Constructors have no side effects, so StrictMode's double render is harmless; `start` runs in the effect.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const store = useMemo(() => make(serverUser), [serverUser])
  useEffect(() => {
    store.start()
    return () => store.dispose()
  }, [store])
  const version = useSyncExternalStore(store.subscribe, store.getVersion)
  return { store, version }
}

function defaultStore(serverUser: string | null): LibraryStore {
  return serverUser ? new ServerLibraryStore(createLibraryApi(), { early: (filter) => takeEarly(serverUser, filter) }) : new LocalLibraryStore()
}
