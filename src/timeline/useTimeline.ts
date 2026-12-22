/**
 * The timeline's data on the main thread (OP-035): one `TimelineIndexLoader` (from the store, per list) and one
 * `TimelineLayoutClient` (the worker) per mounted timeline. The loader's `reset` loads the worker, its `patch` patches
 * it, and a new width or mode lays out again. Each result is committed together with a snapshot of the index taken
 * when it was asked for, so a tile never shows an item from a newer index than its layout (see `snapshot.ts`).
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { isApiError } from '../api/http'
import type { GroupMode, LayoutMode } from './groups'
import type { TimelineIndexLoader } from './indexLoader'
import type { LayoutOptions, LayoutResult, LayoutStyle, PatchOp } from './layout'
import { TimelineLayoutClient, type WorkerFactory } from './layoutClient'
import { TimelineSnapshot } from './snapshot'

export type TimelineStatus = 'loading' | 'ready' | 'error' | 'unsupported'

/** Why the last layout was committed: the anchoring rules differ (a patch knows how positions moved). */
export type TimelineChange = { kind: 'reset' } | { kind: 'layout' } | { kind: 'patch'; ops: PatchOp[] }

export type TimelineData = {
  status: TimelineStatus
  layout: LayoutResult | null
  snapshot: TimelineSnapshot
  change: TimelineChange
  /** Increases with every committed layout. */
  seq: number
  mode: LayoutMode
  /**
   * The loader whose index the layout shows. While a new list (another filter or order) loads, the previous list's
   * layout stays on screen, so nothing flashes; `source` then differs from the loader asked for and `pending` is set.
   */
  source: TimelineIndexLoader | null
  pending: boolean
  /** The content width the layout is for; the component reports it (ResizeObserver). */
  setWidth: (width: number) => void
  retry: () => void
}

/** The list's rows have two lines below this content width. */
export const LIST_TWO_LINE_WIDTH = 720
/** A day's header with buttons in it (`Timeline`'s `groupAction`) has a second line for them below the same width. */
export const TWO_LINE_HEADER = 96

/** Row heights from 04-browse-sort-filter.md section 3.2; phones get smaller day rows. */
export function layoutOptions(width: number, mode: LayoutMode, style: LayoutStyle = 'justified', compact = false, headerAction = false): LayoutOptions {
  const phone = width < 600
  if (style === 'list') {
    // Below 48rem the rows have two lines; touch layouts keep the taller rows (04 section 3.3).
    const row = width < LIST_TWO_LINE_WIDTH ? 56 : compact ? 36 : 48
    return { width, mode: 'flat', style, targetRowHeight: row, gap: 0, headerHeight: 44, groupGap: 0 }
  }
  if (style === 'bento') {
    // By month under a date order, one run otherwise. The cell size follows from the width.
    const flat = mode === 'flat'
    return { width, mode: flat ? 'flat' : 'month', style, targetRowHeight: 180, gap: 8, headerHeight: flat ? 0 : 48, groupGap: flat ? 0 : 16 }
  }
  if (mode === 'flat') return { width, mode, targetRowHeight: phone ? 110 : 180, gap: phone ? 2 : 4, headerHeight: 0, groupGap: 0 }
  if (mode === 'year') return { width, mode, targetRowHeight: 64, gap: 2, headerHeight: 48, groupGap: 16 }
  if (mode === 'month') return { width, mode, targetRowHeight: 110, gap: phone ? 2 : 4, headerHeight: 48, groupGap: 16 }
  const headerHeight = headerAction && width < LIST_TWO_LINE_WIDTH ? TWO_LINE_HEADER : 48
  return { width, mode, targetRowHeight: phone ? 110 : 180, gap: phone ? 2 : 4, headerHeight, groupGap: 16 }
}

type Committed = { layout: LayoutResult | null; snapshot: TimelineSnapshot; change: TimelineChange; seq: number; loader: TimelineIndexLoader | null }

const EMPTY = TimelineSnapshot.empty()

export function useTimeline(
  loader: TimelineIndexLoader | null,
  mode: LayoutMode,
  workerFactory?: WorkerFactory | null,
  style: LayoutStyle = 'justified',
  compact = false,
  headerAction = false,
): TimelineData {
  const [width, setWidthState] = useState(0)
  const [status, setStatus] = useState<{ loader: TimelineIndexLoader | null; status: TimelineStatus }>({ loader: null, status: 'loading' })
  const [committed, setCommitted] = useState<Committed>({ layout: null, snapshot: EMPTY, change: { kind: 'reset' }, seq: 0, loader: null })
  const [attempt, setAttempt] = useState(0)
  /** The client and what the engine holds, for the width and mode effect. */
  const engine = useRef<{
    client: TimelineLayoutClient
    snapshot: TimelineSnapshot
    send: (request: Promise<LayoutResult | null>, snapshot: TimelineSnapshot, change: TimelineChange, commit?: boolean) => void
  } | null>(null)
  const options = useRef<LayoutOptions | null>(null)

  useEffect(() => {
    if (!loader) return
    const client = new TimelineLayoutClient(workerFactory === undefined ? undefined : workerFactory)
    let disposed = false
    let sent = 0
    let done = 0
    const send = (request: Promise<LayoutResult | null>, snapshot: TimelineSnapshot, change: TimelineChange, commit = true) => {
      const mine = ++sent
      request.then(
        (layout) => {
          // Results arrive in order; a later one supersedes this, and a null (no options yet) changes nothing.
          if (disposed || !layout || !commit || mine <= done) return
          done = mine
          setCommitted({ layout, snapshot, change, seq: mine, loader })
        },
        () => {
          // The client falls back in-process when the worker dies; a request that still fails leaves the last layout.
        },
      )
    }
    const state = { client, snapshot: EMPTY, send }
    engine.current = state
    // The options for the new engine. Its empty layout is not shown: the list on screen (this loader's last one, or
    // another list's while this one loads) stays until the index's first layout, so the page neither flashes "no
    // photos" nor loses its scroll anchor.
    if (options.current) send(client.layout(options.current), EMPTY, { kind: 'layout' }, false)
    const reset = () => {
      const index = loader.index!
      state.snapshot = TimelineSnapshot.of(index)
      const { keys, aspects, traits } = index.layoutColumns()
      send(client.load(keys, aspects, traits), state.snapshot, { kind: 'reset' })
    }
    const unsubscribe = loader.subscribe((event) => {
      if (event.type === 'reset') return reset()
      state.snapshot = TimelineSnapshot.of(loader.index!)
      send(client.patch(event.ops), state.snapshot, { kind: 'patch', ops: event.ops })
    })
    if (loader.index) {
      reset()
      setStatus({ loader, status: 'ready' })
    } else {
      setStatus({ loader, status: 'loading' })
    }
    // Revalidates a kept index (a 304 when nothing changed), or fetches the first one.
    loader.load().then(
      () => !disposed && setStatus({ loader, status: 'ready' }),
      (error: unknown) => {
        if (disposed || loader.index) return
        // A server without the timeline index (404, 405): the page falls back to the paged grid. (An album that is
        // gone also answers 404; the grid then says so as it did before.)
        const unsupported = isApiError(error) && (error.status === 404 || error.status === 405)
        setStatus({ loader, status: unsupported ? 'unsupported' : 'error' })
      },
    )
    return () => {
      disposed = true
      unsubscribe()
      client.dispose()
      if (engine.current === state) engine.current = null
    }
  }, [loader, workerFactory, attempt])

  useEffect(() => {
    if (width <= 0) return
    const next = layoutOptions(width, mode, style, compact, headerAction)
    options.current = next
    const state = engine.current
    // Before the index is here the engine holds nothing: that layout is not an empty library, so it is not shown.
    if (state) state.send(state.client.layout(next), state.snapshot, { kind: 'layout' }, state.snapshot !== EMPTY)
  }, [width, mode, style, compact, headerAction])

  const setWidth = useCallback((w: number) => setWidthState((old) => (Math.abs(old - w) < 0.5 ? old : Math.floor(w))), [])
  const retry = useCallback(() => setAttempt((n) => n + 1), [])

  const current = committed.loader === loader
  const ownStatus = status.loader === loader ? status.status : 'loading'
  // Another list is loading: keep the last one on screen until its first layout (not after an error or a fallback).
  const keep = !current && loader !== null && committed.loader !== null && committed.layout !== null && ownStatus !== 'error' && ownStatus !== 'unsupported'
  const shown = current || keep
  return {
    status: ownStatus,
    layout: shown ? committed.layout : null,
    snapshot: shown ? committed.snapshot : EMPTY,
    change: committed.change,
    seq: committed.seq,
    mode,
    source: shown ? committed.loader : null,
    pending: keep,
    setWidth,
    retry,
  }
}

/** Where the grouping mode is remembered, per destination (Photos, Favorites, albums, shared albums). */
const MODE_KEY = 'openphotos.timeline.group.'

export function readMode(destination: string): GroupMode {
  try {
    const value = localStorage.getItem(MODE_KEY + destination)
    return value === 'month' || value === 'year' ? value : 'day'
  } catch {
    return 'day'
  }
}

export function writeMode(destination: string, mode: GroupMode) {
  try {
    localStorage.setItem(MODE_KEY + destination, mode)
  } catch {
    // Private mode or full storage: the choice lasts for this visit only.
  }
}

/** The grouping mode of a destination, remembered across visits. */
export function useGroupMode(destination: string): [GroupMode, (mode: GroupMode) => void] {
  const [state, setState] = useState(() => ({ destination, mode: readMode(destination) }))
  const mode = state.destination === destination ? state.mode : readMode(destination)
  const setMode = useCallback(
    (next: GroupMode) => {
      writeMode(destination, next)
      setState({ destination, mode: next })
    },
    [destination],
  )
  return [mode, setMode]
}
