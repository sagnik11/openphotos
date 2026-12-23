import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type RefObject } from 'react'
import { picturesShown } from './firstPictures'
import { ThumbQueue, type Rank } from './thumbQueue'

/** How far ahead of the viewport a tile starts loading: about one screen above and below. */
export const THUMB_MARGIN = '100% 0px 100% 0px'
/** A thumbnail that did not load is asked for again after these pauses; then the tile says so and offers a retry. */
export const THUMB_RETRY_MS = [2_000, 6_000]

type NearListener = (near: boolean) => void

export type ThumbLoader = {
  queue: ThumbQueue
  /** Calls `listener` when the element comes within the margin (true) or leaves it (false). */
  observe: (element: Element, listener: NearListener) => () => void
  /** Tiles above this page offset (the first screen) load with `fetchpriority="high"`. */
  firstScreen: number
}

const Context = createContext<ThumbLoader | null>(null)
export const ThumbLoaderProvider = Context.Provider

/** One queue, one IntersectionObserver and one scroll listener per grid. */
export function useThumbLoader(queueFactory: () => ThumbQueue = () => new ThumbQueue()): ThumbLoader {
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const queue = useMemo(queueFactory, [])
  const listeners = useRef(new Map<Element, NearListener>())
  // Created on first use: tiles' effects run before the grid's.
  const observer = useRef<IntersectionObserver | null>(null)

  useEffect(() => {
    const onScroll = () => queue.scrolled(window.scrollY, window.innerHeight)
    // deltaMode 1 is lines (Firefox with some mice): about 16 px each; 2 is pages.
    const onWheel = (e: WheelEvent) =>
      queue.wheeled(e.deltaY * (e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? window.innerHeight : 1), window.innerHeight)
    window.addEventListener('scroll', onScroll, { passive: true })
    window.addEventListener('wheel', onWheel, { passive: true })
    return () => {
      window.removeEventListener('scroll', onScroll)
      window.removeEventListener('wheel', onWheel)
      observer.current?.disconnect()
      observer.current = null
      queue.dispose()
    }
  }, [queue])

  return useMemo<ThumbLoader>(
    () => ({
      queue,
      firstScreen: typeof window === 'undefined' ? 0 : window.innerHeight,
      observe(element, listener) {
        if (typeof IntersectionObserver === 'undefined') {
          // No IntersectionObserver (very old browsers, jsdom): everything counts as near; the queue still caps.
          listener(true)
          return () => {}
        }
        observer.current ??= new IntersectionObserver(
          (entries) => {
            for (const entry of entries) listeners.current.get(entry.target)?.(entry.isIntersecting)
          },
          { rootMargin: THUMB_MARGIN },
        )
        const current = observer.current
        listeners.current.set(element, listener)
        current.observe(element)
        return () => {
          listeners.current.delete(element)
          current.unobserve(element)
        }
      },
    }),
    [queue],
  )
}

export type ThumbState = {
  /** Set once the tile's turn has come; null while it shows only the placeholder. */
  src: string | null
  loaded: boolean
  /** It did not load, also after the retries. */
  failed: boolean
  /** Asks again after `failed`. */
  retry: () => void
  priority: 'high' | 'low'
  onLoad: () => void
  onError: () => void
}

/** The thumbnail of one tile: requested when near the viewport and its turn comes, dropped if it leaves first. */
export function useThumb(id: string, url: string | null, ref: RefObject<Element | null>): ThumbState {
  const loader = useContext(Context)
  const [src, setSrc] = useState<string | null>(null)
  const [loaded, setLoaded] = useState(false)
  const [priority, setPriority] = useState<'high' | 'low'>('low')
  const [failed, setFailed] = useState(false)
  const loadedRef = useRef(false)
  // Asking again is a new `attempt`: the same request, in its turn.
  const [attempt, setAttempt] = useState(0)
  const tries = useRef(0)
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)

  useEffect(() => {
    tries.current = 0
    setFailed(false)
    return () => clearTimeout(timer.current)
  }, [id, url])

  useEffect(() => {
    const element = ref.current
    if (!loader || !url || !element) return
    loadedRef.current = false
    setLoaded(false)
    setSrc(null)
    const stop = loader.observe(element, (near) => {
      if (near) {
        const box = element.getBoundingClientRect()
        const rank: Rank = { top: box.top + window.scrollY, left: box.left }
        setPriority(rank.top < loader.firstScreen ? 'high' : 'low')
        // Still within the margin (a screen above and below the viewport)?
        const near = () => {
          const now = element.getBoundingClientRect()
          return now.bottom >= -window.innerHeight && now.top <= 2 * window.innerHeight
        }
        loader.queue.want(id, rank, () => setSrc(url), near)
      } else if (!loadedRef.current) {
        // Scrolled away before the image arrived: clearing src cancels the request.
        loader.queue.cancel(id)
        setSrc(null)
      }
    })
    return () => {
      stop()
      if (!loadedRef.current) loader.queue.cancel(id)
    }
  }, [loader, id, url, ref, attempt])

  const retry = useCallback(() => {
    tries.current = 0
    setFailed(false)
    setAttempt((n) => n + 1)
  }, [])

  return {
    src,
    loaded,
    failed,
    retry,
    priority,
    onLoad: () => {
      loadedRef.current = true
      setLoaded(true)
      loader?.queue.done(id)
      if (loader?.queue.isIdle) picturesShown()
    },
    onError: () => {
      loader?.queue.done(id, false)
      if (loader?.queue.isIdle) picturesShown()
      setSrc(null)
      const pause = THUMB_RETRY_MS[tries.current++]
      if (pause === undefined) setFailed(true)
      else timer.current = setTimeout(() => setAttempt((n) => n + 1), pause)
    },
  }
}
