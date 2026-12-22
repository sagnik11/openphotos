import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { ThumbLoaderProvider, useThumbLoader } from '../grid/thumbLoader'
import { GRID_KEYS, type ClickKind, type GridKey } from '../selection/selection'
import type { Selection } from '../selection/useSelection'
import type { LibraryStore } from '../store/types'
import { groupLabel, tileDate } from '../timeline/labels'
import type { LayoutResult } from '../timeline/layout'
import { moveInLayout } from '../timeline/navigation'
import type { TimelineSnapshot } from '../timeline/snapshot'
import type { TimelineData } from '../timeline/useTimeline'
import { groupAtY, rowsIn, tilesOfRows } from '../timeline/viewport'
import { cx } from '../ui/cx'
import { Scrubber } from './Scrubber'
import { TimelineTile, type TileActions } from './TimelineTile'

/** Rows kept in the DOM beyond the viewport, in screens, each way (04 section 3.2: one screen of overscan). */
export const OVERSCAN_SCREENS = 1
/** The window is moved once the viewport comes within this much (screens) of its edge, not on every scroll event. */
const REWINDOW_MARGIN = 0.25
/** Rows are fetched for the tiles within this many screens of the viewport. */
export const ROW_FETCH_SCREENS = 1
/** Rows are fetched at most this often while the page scrolls slowly. */
const ROW_FETCH_DELAY_MS = 32
/** While the thumbnail queue is paused (fast scrolling), rows are looked at again this often. */
const SETTLE_MS = 100

type Props = {
  data: TimelineData
  /** The grid's accessible name (the page title). */
  label: string
  store: LibraryStore
  selection: Selection
  /** Taps and clicks select instead of opening: something is selected. */
  selecting: boolean
  onOpen: (id: string) => void
  /** Leave out to hide the favorite buttons (an album shared with the user). */
  onToggleFavorite?: (id: string) => void
  onRetry?: (id: string) => void
  /** Shown above the grid, next to the group switch. */
  toolbar?: ReactNode
  /** The index keys are upload times (an `uploaded-*` order): headers say "Uploaded …". */
  uploaded?: boolean
}

type Band = { top: number; bottom: number }

/** What is at the top of the viewport, so a new layout can put it back where it was. */
type Anchor = { id: string; index: number; offset: number }

/**
 * Where the page was, over which layout, when the anchor was last taken (`anchor` is null above the grid). `source` is
 * the list it was taken from: in another list (a filter changed) an anchor that is not in it means the top, not the
 * same position.
 */
type Seen = { anchor: Anchor | null; scrollY: number; layout: LayoutResult; snapshot: TimelineSnapshot; source: unknown }

/** The top bar's height: sticky headers sit below it and jumps land below it. */
function topInset(): number {
  if (typeof document === 'undefined') return 0
  const bar = document.querySelector('.topbar')
  return bar ? bar.getBoundingClientRect().height : 0
}

/** The first row at the top of the viewport, below the top bar and the sticky header. */
function anchorAt(layout: LayoutResult, snapshot: TimelineSnapshot, viewTop: number): Anchor | null {
  const inset = topInset() + layout.options.headerHeight
  const [first, end] = rowsIn(layout, viewTop + inset, viewTop + inset + (window.innerHeight || 800))
  if (first >= end || viewTop <= 0) return null
  const index = layout.rowFirst[first]
  return { id: snapshot.idAt(index), index, offset: layout.rowTop[first] - viewTop }
}

/**
 * True when the page moved since `scrollY` was read because someone scrolled it, not because a new, shorter layout
 * made the browser pull it back to the new end.
 */
function scrolledSince(scrollY: number): boolean {
  const moved = window.scrollY - scrollY
  if (Math.abs(moved) <= 0.5) return false
  const end = document.documentElement.scrollHeight - window.innerHeight
  return moved > 0 || window.scrollY < end - 1
}

const instant = 'instant' as ScrollBehavior

/**
 * The timeline (OP-035): justified rows from the layout worker, grouped by day, month or year under sticky headers,
 * with a scrubber. Only the rows within a screen of the viewport are in the DOM; each tile is its index colour until
 * its row is fetched (for the tiles within a screen, and only once fast scrolling stops), then its ThumbHash and its
 * thumbnail through the same queue as the grid (viewport order, six at a time, paused on fast scrolling, cancelled
 * when the tile leaves). An ARIA `grid` with one tab stop: arrows, Home/End, PageUp/PageDown and Alt+Up/Down move
 * focus across rows of different lengths, Enter opens, Space selects, Shift extends. A new layout (a mode change, a
 * resize, a live insert or removal) keeps the first visible photo where it was on screen.
 */
export function Timeline({ data, label, store, selection, selecting, onOpen, onToggleFavorite, onRetry, toolbar, uploaded = false }: Props) {
  const { t } = useTranslation()
  const { layout, snapshot, setWidth, source } = data
  // The mode of the layout on screen (while a new list loads it may still be the previous one's).
  const mode = layout ? layout.options.mode : data.mode
  const loader = useThumbLoader()
  const queue = loader.queue
  const root = useRef<HTMLDivElement>(null)
  const prefix = useId()
  const [band, setBand] = useState<Band | null>(null)
  const seen = useRef<Seen | null>(null)
  const [focusId, setFocusId] = useState<string | null>(null)
  const pendingFocus = useRef<string | null>(null)

  // Back and Forward change the filter (it is in the URL) and the timeline places the new list itself (the anchor
  // below), so the browser must not also restore a scroll position it saved for that history entry.
  useEffect(() => {
    if (typeof history === 'undefined' || !('scrollRestoration' in history)) return
    const before = history.scrollRestoration
    history.scrollRestoration = 'manual'
    return () => {
      history.scrollRestoration = before
    }
  }, [])

  // The content width, for the layout.
  useLayoutEffect(() => {
    const el = root.current
    if (!el) return
    const measure = () => {
      // No layout (jsdom, a hidden tab): a typical width, so tests and the first paint still get rows.
      setWidth(el.clientWidth || el.getBoundingClientRect().width || 1024)
    }
    measure()
    if (typeof ResizeObserver === 'undefined') return
    let timer: ReturnType<typeof setTimeout> | undefined
    const observer = new ResizeObserver(() => {
      clearTimeout(timer)
      timer = setTimeout(measure, 100)
    })
    observer.observe(el)
    return () => {
      clearTimeout(timer)
      observer.disconnect()
    }
  }, [setWidth])

  /** The window of rows to render, and the anchor; called on scroll (once a frame) and after every layout. */
  const measure = useCallback(
    (force = false, keepAnchor = false) => {
      const el = root.current
      if (!el || !layout) return
      const viewTop = -el.getBoundingClientRect().top
      const screen = window.innerHeight || 800
      setBand((b) => {
        const needTop = viewTop - REWINDOW_MARGIN * screen
        const needBottom = viewTop + (1 + REWINDOW_MARGIN) * screen
        if (!force && b && b.top <= needTop && b.bottom >= needBottom) return b
        return { top: viewTop - OVERSCAN_SCREENS * screen, bottom: viewTop + (1 + OVERSCAN_SCREENS) * screen }
      })
      if (keepAnchor && seen.current) return
      seen.current = { anchor: anchorAt(layout, snapshot, viewTop), scrollY: window.scrollY, layout, snapshot, source }
    },
    [layout, snapshot, source],
  )

  // A new layout: put the anchor back where it was on screen, then window again. In another list (a filter or the
  // order changed) the anchor stays only if it is in the new list; otherwise the new list starts at its top.
  useLayoutEffect(() => {
    if (!layout) return
    const last = seen.current
    const el = root.current
    if (last && el && last.layout !== layout) {
      // Scrolls are looked at once a frame, so the page may have moved since: then the anchor is what is at the top
      // now, in the layout that was on screen. The old one would undo the scroll.
      const a = scrolledSince(last.scrollY) ? anchorAt(last.layout, last.snapshot, -el.getBoundingClientRect().top) : last.anchor
      let index = a ? snapshot.find(a.id) : -1
      if (a && index < 0) {
        if (last.source !== source) window.scrollTo({ top: 0, behavior: instant })
        else index = Math.min(a.index, layout.count - 1)
      }
      if (a && index >= 0) {
        const gridTop = el.getBoundingClientRect().top + window.scrollY
        const y = layout.rowTop[layout.tileRow[index]]
        const target = gridTop + y - a.offset
        if (Math.abs(target - window.scrollY) > 0.5) window.scrollTo({ top: target, behavior: instant })
      }
    }
    measure(true)
  }, [layout, snapshot, measure, source])

  // Scrolling: the window follows once a frame; rows are fetched where the viewport is, once scrolling slows.
  const fetchRows = useCallback(() => {
    const el = root.current
    if (!el || !layout || !layout.count) return
    const viewTop = -el.getBoundingClientRect().top
    const screen = window.innerHeight || 800
    const [first, end] = rowsIn(layout, viewTop - ROW_FETCH_SCREENS * screen, viewTop + (1 + ROW_FETCH_SCREENS) * screen)
    const [from, to] = tilesOfRows(layout, first, end)
    const ids: string[] = []
    for (let i = from; i < to && i < snapshot.count; i++) {
      const id = snapshot.idAt(i)
      if (!store.photo(id)) ids.push(id)
    }
    if (ids.length) void store.loadPhotos(ids)
  }, [layout, snapshot, store])

  useEffect(() => {
    if (!layout) return
    let frame = 0
    let settle: ReturnType<typeof setTimeout> | undefined
    // Rows load where the viewport is once scrolling is slow: the thumbnail queue's pause (fast scrolling or
    // wheeling, a lull of a frame or two in a fling does not end it) holds them back as it holds thumbnails.
    const fetchWhenSlow = () => {
      if (queue.isPaused) {
        settle = setTimeout(fetchWhenSlow, SETTLE_MS)
        return
      }
      settle = undefined
      fetchRows()
    }
    let resized = true
    const onScroll = (e: Event) => {
      if (e.type === 'scroll') resized = false
      if (!frame) {
        frame = requestAnimationFrame(() => {
          frame = 0
          // A resize alone keeps the anchor: what is above the grid may have wrapped and moved it, and the layout for
          // the new width then puts the photo back where it was before that.
          measure(false, resized)
          resized = true
        })
      }
      // At most one fetch per ROW_FETCH_DELAY_MS while a slow scroll goes on.
      if (settle === undefined) settle = setTimeout(fetchWhenSlow, ROW_FETCH_DELAY_MS)
    }
    fetchRows()
    window.addEventListener('scroll', onScroll, { passive: true })
    window.addEventListener('resize', onScroll)
    return () => {
      cancelAnimationFrame(frame)
      clearTimeout(settle)
      window.removeEventListener('scroll', onScroll)
      window.removeEventListener('resize', onScroll)
    }
  }, [layout, measure, fetchRows, queue])

  // What is rendered: the groups and rows that overlap the window.
  const view = useMemo(() => visibleParts(layout, band), [layout, band])

  // Roving focus: the focused tile is the tab stop; when it is not rendered, the first rendered one.
  const renderedIds = useMemo(() => {
    const ids = new Set<string>()
    if (!layout) return ids
    for (const g of view) for (const r of g.rows) for (let i = layout.rowFirst[r]; i < layout.rowFirst[r] + layout.rowCount[r]; i++) ids.add(snapshot.idAt(i))
    return ids
  }, [view, layout, snapshot])
  const firstRendered = view.length && layout && view[0].rows.length ? snapshot.idAt(layout.rowFirst[view[0].rows[0]]) : null
  const tabStop = focusId !== null && renderedIds.has(focusId) ? focusId : firstRendered

  const cellOf = (id: string) => root.current?.querySelector<HTMLElement>(`[role="gridcell"][data-id="${CSS.escape(id)}"]`) ?? null

  // A move to a tile that was not rendered yet lands here once the window has caught up.
  useEffect(() => {
    const id = pendingFocus.current
    if (!id) return
    const el = cellOf(id)
    if (el) {
      pendingFocus.current = null
      el.focus({ preventScroll: true })
      el.scrollIntoView?.({ block: 'nearest', inline: 'nearest' })
    }
  })

  // The handlers tiles call, through one stable object so a tile re-renders only when its own props change.
  const latest = useRef({ selection, selecting, onOpen, onToggleFavorite, onRetry })
  useEffect(() => {
    latest.current = { selection, selecting, onOpen, onToggleFavorite, onRetry }
  })
  const hasFavorite = !!onToggleFavorite
  const hasRetry = !!onRetry
  const actions = useMemo<TileActions>(
    () => ({
      activate(id: string, kind: ClickKind) {
        const l = latest.current
        if (kind === 'range') l.selection.extendTo(id)
        else if (kind === 'toggle' || l.selecting) l.selection.toggle(id)
        else l.onOpen(id)
      },
      check(id: string, kind: ClickKind) {
        const l = latest.current
        if (kind === 'range') l.selection.extendTo(id)
        else l.selection.toggle(id)
      },
      longPress: (id: string) => latest.current.selection.add(id),
      focus: (id: string) => setFocusId(id),
      favorite: hasFavorite ? (id: string) => latest.current.onToggleFavorite?.(id) : undefined,
      retry: hasRetry ? (id: string) => latest.current.onRetry?.(id) : undefined,
    }),
    [hasFavorite, hasRetry],
  )

  function focusIndex(index: number, extend: boolean) {
    if (!layout || index < 0 || index >= snapshot.count) return
    const id = snapshot.idAt(index)
    setFocusId(id)
    if (extend) selection.extendTo(id)
    const el = cellOf(id)
    if (el) {
      el.focus({ preventScroll: true })
      el.scrollIntoView?.({ block: 'nearest', inline: 'nearest' })
      return
    }
    pendingFocus.current = id
    // Not in the DOM: scroll its row to the middle of the viewport; the window follows and renders it.
    const grid = root.current
    if (!grid) return
    const row = layout.tileRow[index]
    const gridTop = grid.getBoundingClientRect().top + window.scrollY
    const top = gridTop + layout.rowTop[row] - window.innerHeight / 2 + layout.rowHeight[row] / 2
    window.scrollTo({ top: Math.max(0, top), behavior: instant })
  }

  function onKeyDown(e: KeyboardEvent<HTMLDivElement>) {
    const target = e.target as HTMLElement
    const cell = target.closest<HTMLElement>('[role="gridcell"][data-index]')
    if (!cell || !layout) return
    const id = cell.dataset.id!
    // The cell's position in the layout being shown.
    const index = Number(cell.dataset.index)
    const onTile = target === cell
    if (onTile && e.key === 'Enter' && !e.ctrlKey && !e.metaKey && !e.shiftKey && !e.altKey) {
      e.preventDefault()
      return selecting ? selection.toggle(id) : onOpen(id)
    }
    if (onTile && e.key === ' ' && !e.ctrlKey && !e.metaKey && !e.altKey) {
      e.preventDefault()
      return e.shiftKey ? selection.extendTo(id) : selection.toggle(id)
    }
    if (!GRID_KEYS.has(e.key)) return
    if (e.altKey && e.key !== 'ArrowUp' && e.key !== 'ArrowDown') return
    e.preventDefault()
    const to = moveInLayout(layout, index, e.key as GridKey, {
      toEnds: e.ctrlKey || e.metaKey,
      byGroup: e.altKey,
      pageHeight: window.innerHeight - topInset(),
    })
    if (to !== index) focusIndex(to, e.shiftKey)
  }

  const rows = layout ? layout.rowTop.length : 0
  const groups = layout ? layout.groupKey.length : 0
  return (
    <ThumbLoaderProvider value={loader}>
      <div className="timeline-tools">{layout && toolbar}</div>
      {!layout && (
        <p className="library-status" role="status">
          {t('library.loading')}
        </p>
      )}
      <div className="timeline-frame">
        <div
          ref={root}
          role="grid"
          aria-label={label}
          aria-multiselectable="true"
          aria-rowcount={mode === 'flat' ? rows : rows + groups}
          aria-busy={!layout || data.pending || undefined}
          className={cx('timeline', `timeline--${mode}`, selecting && 'is-selecting')}
          style={{ height: layout ? layout.totalHeight : undefined }}
          data-count={snapshot.count}
          onKeyDown={onKeyDown}
        >
          {layout &&
            view.map(({ group, rows: groupRows }) => (
              <TimelineGroup
                key={`${mode}-${layout.groupKey[group]}`}
                id={`${prefix}g${group}`}
                layout={layout}
                snapshot={snapshot}
                group={group}
                rows={groupRows}
                selection={selection}
                tabStop={tabStop}
                actions={actions}
                store={store}
                canFavorite={hasFavorite}
                selectLabel={mode === 'month' ? t('timeline.selectMonth') : t('timeline.selectDay')}
                label={label}
                uploaded={uploaded}
              />
            ))}
        </div>
        {layout && layout.count > 0 && layout.monthKey.length > 0 && <Scrubber layout={layout} grid={root} topInset={topInset} />}
      </div>
    </ThumbLoaderProvider>
  )
}

type Part = { group: number; rows: number[] }

/** The groups overlapping the band, each with its rows that overlap it. */
function visibleParts(layout: LayoutResult | null, band: Band | null): Part[] {
  if (!layout || !band || !layout.groupKey.length) return []
  const top = Math.max(0, band.top)
  const bottom = Math.min(layout.totalHeight, band.bottom)
  if (bottom <= top) return []
  const [first, end] = rowsIn(layout, top, bottom)
  const gFirst = groupAtY(layout, top)
  const gLast = groupAtY(layout, bottom)
  const parts: Part[] = []
  for (let g = gFirst; g <= gLast; g++) {
    const from = Math.max(first, layout.groupFirstRow[g])
    const to = Math.min(end, layout.groupFirstRow[g] + layout.groupRowCount[g])
    const list: number[] = []
    for (let r = from; r < to; r++) list.push(r)
    parts.push({ group: g, rows: list })
  }
  return parts
}

type GroupProps = {
  id: string
  layout: LayoutResult
  snapshot: TimelineSnapshot
  group: number
  rows: number[]
  selection: Selection
  tabStop: string | null
  actions: TileActions
  store: LibraryStore
  canFavorite: boolean
  selectLabel: string
  /** The grid's name: a flat layout (no headers) has one row group, named by it. */
  label: string
  uploaded: boolean
}

/**
 * One day, month or year: a `rowgroup` labelled by its sticky header (a row with the date as its `rowheader` and,
 * in day and month mode, a "Select day" checkbox that selects every item of the group, loaded or not), then its rows.
 */
function TimelineGroup({ id, layout, snapshot, group, rows, selection, tabStop, actions, store, canFavorite, selectLabel, label, uploaded }: GroupProps) {
  const { t } = useTranslation()
  const mode = layout.options.mode
  const key = layout.groupKey[group]
  const start = layout.groupStart[group]
  const count = layout.groupCount[group]
  const top = layout.groupTop[group]
  const headerId = `${id}h`
  const flat = mode === 'flat'
  const dateText = mode === 'flat' ? '' : uploaded ? t('timeline.uploadedOn', { date: groupLabel(key, mode) }) : groupLabel(key, mode)
  // How much of the group is selected (only worked out while something is selected).
  let selectedCount = 0
  if (selection.count > 0) for (let i = start; i < start + count; i++) if (selection.has(snapshot.idAt(i))) selectedCount++
  const all = selectedCount === count && count > 0
  const some = selectedCount > 0 && !all
  const ids = () => Array.from({ length: count }, (_, i) => snapshot.idAt(start + i))
  return (
    <div
      role="rowgroup"
      aria-labelledby={flat ? undefined : headerId}
      aria-label={flat ? label : undefined}
      className="timeline-group"
      style={{ top, height: layout.groupHeight[group] - layout.options.groupGap }}
    >
      {!flat && (
      <div role="row" className="timeline-header" style={{ height: layout.options.headerHeight }} aria-rowindex={layout.groupFirstRow[group] + group + 1}>
        <div role="rowheader" id={headerId} className="timeline-header__label">
          <span className="timeline-header__date">{dateText}</span>
          {mode !== 'day' && <span className="timeline-header__count"> · {t('timeline.items', { count })}</span>}
        </div>
        {mode !== 'year' && (
          <div role="gridcell" className="timeline-header__select">
            <button
              type="button"
              role="checkbox"
              className={cx('timeline-select', all && 'is-checked', some && 'is-mixed')}
              aria-checked={all ? true : some ? 'mixed' : false}
              aria-label={`${selectLabel}, ${dateText}`}
              tabIndex={-1}
              onClick={() => selection.setMany(ids(), !all)}
            >
              <span className="timeline-select__box" aria-hidden="true" />
              <span className="timeline-select__text">{selectLabel}</span>
            </button>
          </div>
        )}
      </div>
      )}
      {rows.map((r) => {
        const first = layout.rowFirst[r]
        const n = layout.rowCount[r]
        const height = layout.rowHeight[r]
        const tiles = []
        for (let i = first; i < first + n; i++) {
          const tileId = snapshot.idAt(i)
          tiles.push(
            <TimelineTile
              key={tileId}
              id={tileId}
              index={i}
              x={layout.tileX[i]}
              width={layout.tileWidth[i]}
              height={height}
              color={snapshot.colors[i]}
              flags={snapshot.flags[i]}
              durationMs={snapshot.durations[i]}
              date={tileDate(snapshot.keys[i])}
              photo={store.photo(tileId)}
              selected={selection.has(tileId)}
              tabbable={tileId === tabStop}
              canFavorite={canFavorite}
              actions={actions}
            />,
          )
        }
        return (
          <div
            key={r}
            role="row"
            className="timeline-row"
            aria-rowindex={flat ? r + 1 : r + group + 2}
            style={{ transform: `translateY(${layout.rowTop[r] - top}px)`, height }}
          >
            {tiles}
          </div>
        )
      })}
    </div>
  )
}
