import { useEffect, useRef, useState, type CSSProperties, type KeyboardEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { ThumbLoaderProvider, useThumbLoader } from '../grid/thumbLoader'
import { matchCommand } from '../keys/shortcuts'
import { moveByBoxes, moveInRows, type ClickKind, type GridKey } from '../selection/selection'
import type { Selection } from '../selection/useSelection'
import type { Photo } from '../types'
import { Button } from '../ui/Button'
import { cx } from '../ui/cx'
import { PhotoCard } from './PhotoCard'

type Props = {
  photos: Photo[]
  /** The grid's accessible name (the page title). */
  label: string
  selection: Selection
  /** Taps and clicks select instead of opening: something is selected, or the album's photo picker. */
  selecting: boolean
  onOpen: (photo: Photo) => void
  /** Leave out to hide the favorite buttons. */
  onToggleFavorite?: (id: string) => void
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

/**
 * The photo grid (OP-040): an ARIA `grid` with one tab stop (roving tabindex). Arrows move focus by a tile, Home and
 * End to the ends of the row (with Ctrl or Cmd, of the list), PageUp and PageDown by a screen; Enter opens, Space
 * selects, Shift with an arrow or a click selects a range. Selection is kept by id (`useSelection`), so it survives
 * the row windowing, which keeps only the rows near the viewport in the DOM: focus moved to a tile outside it
 * scrolls there first and lands once the tile is rendered.
 */
export function PhotoGrid({ photos, label, selection, selecting, paging, onOpen, onToggleFavorite, onRetry }: Props) {
  const loader = useThumbLoader()
  const grid = useRef<HTMLDivElement>(null)
  const windowed = !!paging
  const win = useRowWindow(grid, photos.length, windowed)
  // The server grid lays out in rows of `columns`; the browser-only grid flows in masonry columns, so each tile is a
  // row of its own there and arrows follow the tiles' positions on screen.
  const columns = windowed ? win.columns : 1
  const rows = Math.ceil(photos.length / columns)
  const first = windowed && win.rowHeight ? Math.min(win.first, rows) : 0
  const last = windowed && win.rowHeight ? Math.min(win.last, rows) : rows
  const offset = first * columns
  const shown = windowed ? photos.slice(offset, last * columns) : photos
  const style: CSSProperties | undefined =
    windowed && win.rowHeight
      ? {
          gridTemplateColumns: `repeat(${win.columns}, minmax(0, 1fr))`,
          paddingBlockStart: first * win.rowHeight,
          paddingBlockEnd: (rows - last) * win.rowHeight,
        }
      : undefined

  // Roving focus: the focused tile is the tab stop; when it is not rendered (scrolled away), the first rendered one.
  const [focusId, setFocusId] = useState<string | null>(null)
  const pendingFocus = useRef<string | null>(null)
  const tabStop = focusId !== null && shown.some((p) => p.id === focusId) ? focusId : (shown[0]?.id ?? null)

  const cells = () => [...(grid.current?.querySelectorAll<HTMLElement>('[role="gridcell"]') ?? [])]
  const cellOf = (id: string) => cells().find((el) => el.dataset.id === id)

  // A move to a tile that was not rendered yet lands here once the window has caught up.
  useEffect(() => {
    const id = pendingFocus.current
    if (!id) return
    const el = cellOf(id)
    if (el) {
      pendingFocus.current = null
      focusCell(el)
    }
  })

  // The focused photo was removed: focus goes to the one in its place.
  const lastIndex = useRef<number | null>(null)
  useEffect(() => {
    if (lastIndex.current === null || !focusId || !photos.length) return
    if (document.activeElement && document.activeElement !== document.body) return
    if (photos.some((p) => p.id === focusId)) return
    const at = Math.min(lastIndex.current, photos.length - 1)
    lastIndex.current = null
    moveFocus(at, false)
  })

  function moveFocus(index: number, extend: boolean, from: string | null = null) {
    const target = photos[index]
    if (!target) return
    setFocusId(target.id)
    if (extend) selection.extendTo(target.id, from)
    const el = cellOf(target.id)
    if (el) return focusCell(el)
    pendingFocus.current = target.id
    // Not in the DOM: scroll its row into view; the window follows on the scroll event and renders it.
    const box = grid.current?.getBoundingClientRect()
    if (!box || !win.rowHeight) return
    const rowTop = box.top + window.scrollY + Math.floor(index / columns) * win.rowHeight
    window.scrollTo({ top: Math.max(0, rowTop - window.innerHeight / 2 + win.rowHeight / 2) })
  }

  function onKeyDown(e: KeyboardEvent<HTMLDivElement>) {
    const target = e.target as HTMLElement
    const cell = target.closest<HTMLElement>('[role="gridcell"]')
    if (!cell) return
    const index = Number(cell.dataset.index)
    const photo = photos[index]
    if (!photo) return
    // Focus can sit on a tile's own button after a click (and after the viewer it opened closes): arrows still
    // move from there, but Enter and Space stay with the button.
    const onTile = target === cell
    const command = matchCommand(e, ['open', 'toggle', 'extend', 'gridMove', 'gridRowEnds', 'gridEnds', 'gridPage'])
    if (!command) return
    if (command === 'open' || command === 'toggle' || (command === 'extend' && e.key === ' ')) {
      if (!onTile) return
      e.preventDefault()
      if (command === 'extend') return selection.extendTo(photo.id)
      return command === 'toggle' || selecting ? selection.toggle(photo.id) : onOpen(photo)
    }
    e.preventDefault()
    const key = e.key as GridKey
    let to: number
    if (windowed) {
      const pageRows = win.rowHeight ? Math.max(1, Math.floor(window.innerHeight / win.rowHeight) - 1) : 1
      to = moveInRows(key, index, { count: photos.length, columns, pageRows }, e.ctrlKey || e.metaKey)
    } else {
      to = moveByBoxes(key, index, cells().map((el) => el.getBoundingClientRect()), window.innerHeight)
    }
    if (to !== index) moveFocus(to, command === 'extend', photo.id)
  }

  function activate(photo: Photo, kind: ClickKind) {
    if (kind === 'range') selection.extendTo(photo.id, focusId)
    else if (kind === 'toggle' || selecting) selection.toggle(photo.id)
    else onOpen(photo)
  }

  function check(photo: Photo, kind: ClickKind) {
    if (kind === 'range') selection.extendTo(photo.id)
    else selection.toggle(photo.id)
  }

  const rowGroups: Photo[][] = []
  for (let i = 0; i < shown.length; i += columns) rowGroups.push(shown.slice(i, i + columns))

  return (
    <ThumbLoaderProvider value={loader}>
      {/* The server library loads in pages, so it lays out in rows: a new page adds rows at the end instead
          of re-flowing the columns above (the browser-only library keeps its masonry columns), and only the
          rows near the viewport are in the DOM. Row elements are `display: contents`, so they do not change
          the layout. */}
      <div
        ref={grid}
        role="grid"
        aria-label={label}
        aria-multiselectable="true"
        aria-rowcount={rows}
        className={cx('photo-grid', windowed && 'photo-grid--rows', selecting && 'is-selecting')}
        style={style}
        data-count={photos.length}
        onKeyDown={onKeyDown}
      >
        {rowGroups.map((group, r) => (
          // Rows of the server grid are keyed by position, so a photo arriving at the top moves one tile per row
          // instead of re-mounting them all; a masonry "row" is one tile, keyed by it.
          <div key={windowed ? `r${first + r}` : group[0]!.id} role="row" className="photo-row" aria-rowindex={first + r + 1}>
            {group.map((photo, i) => (
              <PhotoCard
                key={photo.id}
                photo={photo}
                index={offset + r * columns + i}
                selected={selection.has(photo.id)}
                tabbable={photo.id === tabStop}
                onActivate={activate}
                onCheck={check}
                onLongPress={(p) => selection.add(p.id)}
                onFocusTile={(p) => {
                  lastIndex.current = photos.indexOf(p)
                  setFocusId(p.id)
                }}
                onToggleFavorite={onToggleFavorite}
                onRetry={onRetry}
              />
            ))}
          </div>
        ))}
      </div>
      {/* Keyed by length so a page that did not fill the margin asks for the next one. */}
      {paging?.hasMore && <Sentinel key={photos.length} onLoadMore={paging.onLoadMore} />}
    </ThumbLoaderProvider>
  )
}

function focusCell(el: HTMLElement) {
  el.focus({ preventScroll: true })
  el.scrollIntoView?.({ block: 'nearest', inline: 'nearest' })
}
