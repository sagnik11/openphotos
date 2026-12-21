import { useEffect, useRef, useState, type CSSProperties } from 'react'
import { useTranslation } from 'react-i18next'
import { ThumbLoaderProvider, useThumbLoader } from '../grid/thumbLoader'
import type { Photo } from '../types'
import { Button } from '../ui/Button'
import { PhotoCard } from './PhotoCard'

type Props = {
  photos: Photo[]
  selected: string[]
  onOpen: (photo: Photo) => void
  onToggleSelect: (id: string) => void
  onToggleFavorite: (id: string) => void
  /** Server library: more pages exist; `onLoadMore` fetches the next when the end is about two screens away. */
  paging?: { hasMore: boolean; onLoadMore: () => void }
  onRetry?: (id: string) => void
}

/** The next page is asked for when the end of the grid is within this margin (about two screens). */
export const SENTINEL_MARGIN = '0px 0px 200% 0px'

function Sentinel({ onLoadMore }: { onLoadMore: () => void }) {
  const { t } = useTranslation()
  const ref = useRef<HTMLDivElement>(null)
  const latest = useRef(onLoadMore)
  useEffect(() => {
    latest.current = onLoadMore
  })
  const observable = typeof IntersectionObserver !== 'undefined'
  useEffect(() => {
    const element = ref.current
    if (!element || !observable) return
    const observer = new IntersectionObserver((entries) => entries.some((e) => e.isIntersecting) && latest.current(), {
      rootMargin: SENTINEL_MARGIN,
    })
    observer.observe(element)
    return () => observer.disconnect()
  }, [observable])
  if (!observable) {
    return (
      <div className="grid-more">
        <Button onClick={onLoadMore}>{t('library.loadMore')}</Button>
      </div>
    )
  }
  return <div ref={ref} className="grid-sentinel" data-testid="grid-sentinel" aria-hidden="true" />
}

/** Rows kept in the DOM above and below the viewport, in screens. */
export const OVERSCAN_SCREENS = 1.5

type Window = { columns: number; rowHeight: number; first: number; last: number }

const ALL: Window = { columns: 1, rowHeight: 0, first: 0, last: Number.POSITIVE_INFINITY }

/**
 * Row windowing for the server grid: tiles are squares of equal height in rows, so only the rows within
 * `OVERSCAN_SCREENS` of the viewport are rendered and padding stands in for the rest. Until a row has been
 * measured (and where layout gives no sizes, as in jsdom) every tile renders.
 */
function useRowWindow(grid: React.RefObject<HTMLDivElement | null>, count: number, enabled: boolean): Window {
  const [win, setWin] = useState<Window>(ALL)
  useEffect(() => {
    const el = grid.current
    if (!enabled || !el) return
    let frame = 0
    const measure = () => {
      frame = 0
      const style = getComputedStyle(el)
      const gap = parseFloat(style.rowGap) || 0
      const columnGap = parseFloat(style.columnGap) || 0
      const rem = parseFloat(getComputedStyle(document.documentElement).fontSize) || 16
      const minTile = (window.matchMedia?.('(min-width: 60rem)').matches ? 11 : 9.5) * rem
      const width = el.clientWidth - (parseFloat(style.paddingLeft) || 0) - (parseFloat(style.paddingRight) || 0)
      const columns = Math.max(1, Math.floor((width + columnGap) / (minTile + columnGap)))
      const card = el.querySelector<HTMLElement>('.photo-card')
      const measured = card && card.offsetHeight > 0 ? card.offsetHeight + gap : 0
      const top = el.getBoundingClientRect().top + window.scrollY
      const overscan = OVERSCAN_SCREENS * window.innerHeight
      setWin((w) => {
        // No tile in the window (scrolled past the end while rows were removed): keep the last height.
        const rowHeight = width > 0 ? measured || w.rowHeight : 0
        if (!rowHeight) return w.columns === columns && w.rowHeight === 0 ? w : { ...ALL, columns }
        const first = Math.max(0, Math.floor((window.scrollY - top - overscan) / rowHeight))
        const last = Math.max(first + 1, Math.ceil((window.scrollY + window.innerHeight - top + overscan) / rowHeight))
        return w.columns === columns && w.rowHeight === rowHeight && w.first === first && w.last === last
          ? w
          : { columns, rowHeight, first, last }
      })
    }
    const schedule = () => {
      if (!frame) frame = requestAnimationFrame(measure)
    }
    measure()
    window.addEventListener('scroll', schedule, { passive: true })
    window.addEventListener('resize', schedule)
    return () => {
      cancelAnimationFrame(frame)
      window.removeEventListener('scroll', schedule)
      window.removeEventListener('resize', schedule)
    }
  }, [grid, enabled, count])
  return win
}

export function PhotoGrid({ photos, selected, paging, onRetry, ...handlers }: Props) {
  const loader = useThumbLoader()
  const grid = useRef<HTMLDivElement>(null)
  const windowed = !!paging
  const win = useRowWindow(grid, photos.length, windowed)
  const rows = Math.ceil(photos.length / win.columns)
  const first = windowed && win.rowHeight ? Math.min(win.first, rows) : 0
  const last = windowed && win.rowHeight ? Math.min(win.last, rows) : rows
  const shown = windowed ? photos.slice(first * win.columns, last * win.columns) : photos
  const style: CSSProperties | undefined =
    windowed && win.rowHeight
      ? {
          gridTemplateColumns: `repeat(${win.columns}, minmax(0, 1fr))`,
          paddingBlockStart: first * win.rowHeight,
          paddingBlockEnd: (rows - last) * win.rowHeight,
        }
      : undefined
  return (
    <ThumbLoaderProvider value={loader}>
      {/* The server library loads in pages, so it lays out in rows: a new page adds rows at the end instead
          of re-flowing the columns above (the browser-only library keeps its masonry columns), and only the
          rows near the viewport are in the DOM. */}
      <div
        ref={grid}
        className={windowed ? 'photo-grid photo-grid--rows' : 'photo-grid'}
        style={style}
        data-count={photos.length}
      >
        {shown.map((photo, i) => (
          <PhotoCard
            key={photo.id}
            photo={photo}
            index={windowed ? first * win.columns + i : i}
            selected={selected.includes(photo.id)}
            onRetry={onRetry}
            {...handlers}
          />
        ))}
      </div>
      {/* Keyed by length so a page that did not fill the margin asks for the next one. */}
      {paging?.hasMore && <Sentinel key={photos.length} onLoadMore={paging.onLoadMore} />}
    </ThumbLoaderProvider>
  )
}
