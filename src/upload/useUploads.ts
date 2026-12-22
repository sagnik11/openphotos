import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react'
import { useAuth } from '../auth/session'
import { createHttpTransport, detectServer } from './api'
import type { UploadNotice } from './announce'
import { browserAdaptive } from './connection'
import { UploadEngine, type UploadInput, type UploadSnapshot } from './engine'
import { filterUploadable, isEmptyMedia, recheckEmpty } from './files'
import { createWorkerHasher } from './hasher'
import { keepForSignIn, keptFor, takeOver } from './keep'
import { createDefaultQueueStore } from './queueStore'

/** Whether an OpenPhotos server is there to upload to. Checked once at startup; false until proven. */
export function useServerAvailable(detect: () => Promise<boolean> = detectServer): boolean {
  const [available, setAvailable] = useState(false)
  useEffect(() => {
    let live = true
    void detect().then((found) => {
      // Only a positive answer changes state, so browser-only mode renders exactly as before.
      if (live && found) setAvailable(true)
    })
    return () => {
      live = false
    }
    // Detect once per mount.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])
  return available
}

export function createDefaultEngine(): UploadEngine {
  return new UploadEngine({
    transport: createHttpTransport(),
    hasher: createWorkerHasher(),
    store: createDefaultQueueStore(),
    options: { adaptive: browserAdaptive(), ahead: 24 },
  })
}

const EMPTY: UploadSnapshot = {
  items: [],
  summary: {
    total: 0,
    queued: 0,
    active: 0,
    paused: 0,
    done: 0,
    duplicate: 0,
    failed: 0,
    interrupted: 0,
    busy: false,
    bytesTotal: 0,
    bytesDone: 0,
    percent: 0,
    speed: 0,
    etaSeconds: null,
    offline: false,
    storage: null,
  },
}
const noopSubscribe = () => () => {}

export type UploadActions = Pick<
  UploadEngine,
  'pause' | 'resume' | 'cancel' | 'retry' | 'pauseAll' | 'resumeAll' | 'cancelAll' | 'clearFinished'
>

export type Uploads = {
  engine: UploadEngine | null
  /** The engine's commands, bound, so they can be passed straight to event handlers. */
  actions: UploadActions | null
  snapshot: UploadSnapshot
  notice: UploadNotice | null
  /** Filters unsupported files (reported in `notice`) and queues the rest; with `albumId`, into that album. */
  addFiles: (inputs: UploadInput[], albumId?: string | null) => void
  dismissNotice: () => void
}

/**
 * Binds an upload engine to React. With `enabled` false there is no engine and nothing is created. If the session ends
 * while files are being sent, the engine waits for the same person to sign in again (keep.ts).
 */
export function useUploads(enabled: boolean, makeEngine: () => UploadEngine = createDefaultEngine): Uploads {
  const { state: auth } = useAuth()
  const userId = auth.status === 'signed-in' ? auth.user.id : null
  const engine = useMemo(() => (enabled ? (keptFor(userId) ?? makeEngine()) : null), [enabled, makeEngine, userId])
  const snapshot = useSyncExternalStore(engine ? engine.subscribe : noopSubscribe, engine ? engine.getSnapshot : () => EMPTY)
  const [notice, setNotice] = useState<UploadNotice | null>(null)
  const noticeId = useRef(0)
  /** Counts up when files that are still being looked at must not be queued any more. */
  const intake = useRef(0)

  useEffect(() => {
    intake.current++ // nobody would see what the engine before this one still queued
    if (!engine) return
    takeOver(engine)
    const detach = engine.attach()
    void engine.restore()
    return () => {
      detach()
      if (userId !== null) keepForSignIn(userId, engine)
    }
  }, [engine, userId])

  const addFiles = useCallback(
    (inputs: UploadInput[], albumId: string | null = null) => {
      if (!engine || inputs.length === 0) return
      const empty = new Set(inputs.filter(isEmptyMedia))
      let first: number | null = null
      if (empty.size < inputs.length) {
        const { accepted, skipped } = filterUploadable(inputs.filter((input) => !empty.has(input)))
        const { added, resumed } = engine.add(accepted, { albumId })
        first = ++noticeId.current
        setNotice({ id: first, added, resumed, skipped })
      }
      if (empty.size === 0) return
      // The others do not wait for the second look at these.
      const began = intake.current
      void recheckEmpty([...empty]).then(({ accepted, skipped }) => {
        if (intake.current !== began) return
        const { added, resumed } = engine.add(accepted, { albumId })
        const id = ++noticeId.current
        // The files skipped at first stay named, if that notice is still the one shown.
        setNotice((shown) => ({ id, added, resumed, skipped: shown?.id === first ? [...shown.skipped, ...skipped] : skipped }))
      })
    },
    [engine],
  )

  const actions = useMemo<UploadActions | null>(
    () =>
      engine && {
        pause: (id) => engine.pause(id),
        resume: (id) => engine.resume(id),
        cancel: (id) => engine.cancel(id),
        retry: (id) => engine.retry(id),
        pauseAll: () => engine.pauseAll(),
        resumeAll: () => engine.resumeAll(),
        cancelAll: () => {
          intake.current++
          engine.cancelAll()
        },
        clearFinished: () => engine.clearFinished(),
      },
    [engine],
  )

  return { engine, actions, snapshot, notice, addFiles, dismissNotice: useCallback(() => setNotice(null), []) }
}

/**
 * While uploads run: ask the browser to warn before the tab closes, and keep the screen awake where the
 * Wake Lock API exists (mobile browsers pause a page when the screen turns off).
 */
export function useKeepTabOpen(busy: boolean) {
  useEffect(() => {
    if (!busy) return
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault()
      event.returnValue = ''
    }
    window.addEventListener('beforeunload', warn)

    let lock: WakeLockSentinel | null = null
    let asking = false
    let stopped = false
    const acquire = async () => {
      if (!('wakeLock' in navigator) || document.visibilityState !== 'visible') return
      // One at a time: a second lock would be forgotten, and would keep the screen on after the uploads.
      if (asking || (lock && !lock.released)) return
      asking = true
      try {
        const sentinel = await navigator.wakeLock.request('screen')
        if (stopped) void sentinel.release().catch(() => {})
        else lock = sentinel
      } catch {
        // Refused (low battery, no permission): the warning above is still in place.
      } finally {
        asking = false
      }
    }
    // The browser drops the lock when the page is hidden; take it again when it is shown.
    const onVisible = () => void acquire()
    document.addEventListener('visibilitychange', onVisible)
    void acquire()

    return () => {
      stopped = true
      window.removeEventListener('beforeunload', warn)
      document.removeEventListener('visibilitychange', onVisible)
      void lock?.release().catch(() => {})
    }
  }, [busy])
}
