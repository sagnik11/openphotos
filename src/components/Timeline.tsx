import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type DragEvent, type KeyboardEvent, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { endPhotoDrag, photoDrag, startPhotoDrag } from '../dnd/photoDrag'
import { ThumbLoaderProvider, useThumbLoader } from '../grid/thumbLoader'
import { matchCommand } from '../keys/shortcuts'
import type { ClickKind, GridKey } from '../selection/selection'
import type { Selection } from '../selection/useSelection'
import type { LibraryStore } from '../store/types'
import { groupLabel, tileDate } from '../timeline/labels'
import type { LayoutResult } from '../timeline/layout'
import { dropAnchor, stepAnchor, type MoveStep } from '../timeline/reorder'
import { moveInLayout } from '../timeline/navigation'
import type { TimelineSnapshot } from '../timeline/snapshot'
import type { TimelineData } from '../timeline/useTimeline'
import { groupAtY, rowsIn, tilesOfRows } from '../timeline/viewport'
import { LIST_TWO_LINE_WIDTH, TWO_LINE_HEADER } from '../timeline/useTimeline'
import { cx } from '../ui/cx'
import { Loading } from '../ui/Loading'
import { onReturnFocus } from '../ui/returnFocus'
import { gridTemplate, nextSort, RESIZE_STEP, visibleColumns, widthOf, clampWidth, type ColumnKey, type DataColumn } from './listColumns'
import { ListHeader, ListRow, type ListConfig } from './ListView'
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
  /** The list view's columns and order; needed once the layout is a list's. */
  list?: ListConfig
  /** Photos can be dragged out of the grid (onto an album in the sidebar). */
  draggable?: boolean
  /**
   * The grid is in an album's manual order and the user may change it (OP-041): photos move by dragging within the
   * grid, or with Ctrl/Cmd+Shift and an arrow, Home or End. `before` null is the end.
   */
  onReorder?: (ids: string[], before: string | null) => void
  /** Buttons in each day's header (the "No location" view, OP-047). */
  groupAction?: (group: TimelineDay) => ReactNode
  /**
   * The groups are not dates (what a search found): the name of the one that begins with this item, and of the
   * checkbox that selects it. There is then no scrubber.
   */
  groups?: { name: (firstId: string) => string; select: string }
  /** Move the focus to this item ("jump to date"); a new object asks again. */
  focusRequest?: { id: string } | null
}

const MOVE_KEYS: Readonly<Record<string, MoveStep>> = {
  ArrowLeft: 'earlier',
  ArrowUp: 'earlier',
  ArrowRight: 'later',
  ArrowDown: 'later',
  Home: 'start',
  End: 'end',
}

/** One day of the timeline: its ordinal (`dayOf`), its header's text, and its photos, loaded or not. */
export type TimelineDay = { key: number; label: string; count: number; ids: () => string[] }

/** The grid's focused cell in the list: a column of a row, or of the header. */
type ListCell = { header: boolean; column: ColumnKey }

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

/** Whether some of this item is on screen, with the grid's top at `gridTop` in the viewport. */
function inView(layout: LayoutResult, index: number, gridTop: number): boolean {
  const top = gridTop + layout.rowTop[layout.tileRow[index]]
  // Not the row's height: in bento a taller photo beside it may still be in view.
  return top < window.innerHeight && top + layout.tileHeight[index] > 0
}

const instant = 'instant' as ScrollBehavior

/**
 * The library's grid in all three views (OP-038): the timeline, the list and the bento grid are layouts of the same
 * index, so they share the window of rendered rows, row fetching, the scroll anchor (switching views keeps the first
 * visible photo at the top), selection, live updates and the viewer's order.
 *
 * The timeline (OP-035): justified rows from the layout worker, grouped by day, month or year under sticky headers,
 * with a scrubber. Only the rows within a screen of the viewport are in the DOM; each tile is its index colour until
 * its row is fetched (for the tiles within a screen, and only once fast scrolling stops), then its ThumbHash and its
 * thumbnail through the same queue as the grid (viewport order, six at a time, paused on fast scrolling, cancelled
 * when the tile leaves). An ARIA `grid` with one tab stop: arrows, Home/End, PageUp/PageDown and Alt+Up/Down move
 * focus across rows of different lengths, Enter opens, Space selects, Shift extends. A new layout (a mode change, a
 * resize, a live insert or removal) keeps the first visible photo where it was on screen.
 */
export function Timeline({ data, label, store, selection, selecting, onOpen, onToggleFavorite, onRetry, toolbar, uploaded = false, list, draggable = false, onReorder, groupAction, groups: named, focusRequest }: Props) {
  const { t } = useTranslation()
  const { layout, snapshot, setWidth, source } = data
  // The mode of the layout on screen (while a new list loads it may still be the previous one's).
  const mode = layout ? layout.options.mode : data.mode
  const style = layout ? layout.options.style : 'justified'
  const isList = style === 'list' && !!list
  const narrow = !!layout && layout.options.width < LIST_TWO_LINE_WIDTH
  const listData = useMemo<DataColumn[]>(
    () => (list && layout ? visibleColumns(list.prefs, list.shared, layout.options.width, LIST_TWO_LINE_WIDTH) : []),
    [list, layout],
  )
  const columnKey = listData.join()
  const columns = useMemo<ColumnKey[]>(() => ['select', 'name', ...(columnKey ? (columnKey.split(',') as DataColumn[]) : [])], [columnKey])
  const [listCell, setListCell] = useState<ListCell>({ header: false, column: 'name' })
  const focusColumn: ColumnKey = columns.includes(listCell.column) ? listCell.column : 'name'
  const loader = useThumbLoader()
  const queue = loader.queue
  const root = useRef<HTMLDivElement>(null)
  const prefix = useId()
  const [band, setBand] = useState<Band | null>(null)
  const seen = useRef<Seen | null>(null)
  /** The grid's top on the page when it was last looked at. */
  const gridAt = useRef<number | null>(null)
  const [focusId, setFocusId] = useState<string | null>(null)
  /** A tile that is to take focus once it is drawn, and the layout the page was scrolled to it in. */
  const pendingFocus = useRef<{ id: string; layout: LayoutResult } | null>(null)
  // The item focus was on last, and where: a Shift+click selects from it, and focus returns there (or next to it)
  // when a new layout takes its element away. `el` is null once it left the page for another reason (scrolling).
  // `onScreen`: it was in view in the layout before this one, and is to stay in view. `movedAway`: the list changed and
  // put it more than a screen from what the page is looking at (a new date), which the page does not go after.
  const lastFocus = useRef<{ id: string; index: number; el: HTMLElement | null; lost?: boolean; onScreen?: boolean; movedAway?: boolean } | null>(null)
  const laidOut = useRef(layout)
  const clickFrom = useRef<string | null>(null)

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

  /** How far the grid moved on the page since the last call: something above it came, went or changed height. */
  const takeShift = useCallback(() => {
    if (!root.current) return 0
    const top = root.current.getBoundingClientRect().top + window.scrollY
    const shift = gridAt.current === null ? 0 : top - gridAt.current
    gridAt.current = top
    return shift
  }, [])

  /** Scrolls along with such a shift, so the photos stay where they are, unless the grid's top is in view. */
  const followShift = useCallback(() => {
    const shift = takeShift()
    const last = seen.current
    if (!last || gridAt.current === null || Math.abs(shift) <= 0.5) return
    // At the end of the page the browser has pulled it back already: from where it was, not a second time.
    const scrolled = scrolledSince(last.scrollY)
    const target = (scrolled ? window.scrollY : last.scrollY) + shift
    if (target <= gridAt.current) return
    if (Math.abs(target - window.scrollY) > 0.5) window.scrollTo({ top: target, behavior: instant })
    // Not a scroll of the user's: the anchor stays. (One not looked at yet still counts.)
    last.scrollY = scrolled ? last.scrollY + shift : window.scrollY
  }, [takeShift])

  // The browser's own scroll anchoring is off meanwhile (Safari has none): it corrects at a moment of its own, and
  // photos were in the wrong place until then. What the page puts above the grid mostly comes with a render of the page,
  // and so of the grid; the observer is for the rest.
  useLayoutEffect(() => {
    const el = root.current
    if (!el || typeof ResizeObserver === 'undefined') return
    const page = document.documentElement.style
    const before = page.overflowAnchor
    page.overflowAnchor = 'none'
    const observer = new ResizeObserver(followShift)
    for (let above = el.parentElement; above && above !== document.body; above = above.parentElement) observer.observe(above)
    return () => {
      page.overflowAnchor = before
      observer.disconnect()
    }
  }, [followShift])

  // A new layout takes the shift itself, below.
  useLayoutEffect(() => {
    if (!seen.current || seen.current.layout === layout) followShift()
  })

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
      // Nothing moved: the anchor stays. (After a switch of views it is the photo that was kept, which need not
      // start a row in the new one; switching again keeps the same photo.)
      if (!force && seen.current?.layout === layout && Math.abs(seen.current.scrollY - window.scrollY) <= 0.5) return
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
      const shift = takeShift()
      const focus = lastFocus.current
      if (focus?.el && !(focus.lost && focus.onScreen)) {
        const moved = scrolledSince(last.scrollY) ? 0 : window.scrollY - last.scrollY
        const index = last.snapshot.find(focus.id)
        focus.onScreen = index >= 0 && inView(last.layout, index, el.getBoundingClientRect().top - shift + moved)
      }
      const switched = last.layout.options.style !== layout.options.style
      // Scrolls are looked at once a frame, so the page may have moved since: then the anchor is what is at the top
      // now, in the layout that was on screen. The old one would undo the scroll.
      const a = scrolledSince(last.scrollY) ? anchorAt(last.layout, last.snapshot, shift - el.getBoundingClientRect().top) : last.anchor
      let index = a ? snapshot.find(a.id) : -1
      if (a && index < 0) {
        if (last.source !== source) window.scrollTo({ top: 0, behavior: instant })
        else index = Math.min(a.index, layout.count - 1)
      }
      // The page keeps its place (the anchor below) rather than follow a focused photo that the list moved far from it.
      // In the same list, a photo only seems far while a shorter layout on the way holds the page back: it is followed.
      if (focus?.el && last.snapshot !== snapshot) {
        const at = snapshot.find(focus.id)
        if (at >= 0 && at < layout.count && index >= 0) {
          const apart = Math.abs(layout.rowTop[layout.tileRow[at]] - layout.rowTop[layout.tileRow[index]])
          if (apart >= window.innerHeight) {
            focus.onScreen = false
            focus.movedAway = true
          }
        }
      }
      if (a && index >= 0) {
        const gridTop = el.getBoundingClientRect().top + window.scrollY
        const y = layout.rowTop[layout.tileRow[index]]
        // Views have rows of different heights: a row that was partly above the headers is brought below them.
        const offset = switched ? Math.max(a.offset, topInset() + layout.options.headerHeight) : a.offset
        const target = gridTop + y - offset
        if (Math.abs(target - window.scrollY) > 0.5) window.scrollTo({ top: target, behavior: instant })
        if (switched) {
          seen.current = { anchor: { id: a.id, index, offset }, scrollY: window.scrollY, layout, snapshot, source }
          measure(true, true)
          return
        }
      }
    }
    measure(true)
  }, [layout, snapshot, measure, source, takeShift])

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
          // First, or the browser pulling the page back at its end would pass for the user's scroll.
          followShift()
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
  }, [layout, measure, fetchRows, queue, followShift])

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

  /** The element that takes focus for an item: its tile, or the focused column's cell of its row. */
  const cellOf = (id: string, column: ColumnKey = focusColumn) =>
    root.current?.querySelector<HTMLElement>(
      isList ? `[role="row"][data-id="${CSS.escape(id)}"] [data-col="${column}"]` : `[role="gridcell"][data-id="${CSS.escape(id)}"]`,
    ) ?? null

  // A move to a tile that was not rendered yet lands here once the window has caught up.
  useEffect(() => {
    const pending = pendingFocus.current
    if (!pending) return
    const el = cellOf(pending.id)
    if (el) {
      pendingFocus.current = null
      el.focus({ preventScroll: true })
      el.scrollIntoView?.({ block: 'nearest', inline: 'nearest' })
    } else if (layout && pending.layout !== layout) {
      // Another layout arrived before the tile was drawn (they come from a worker): it is somewhere else now.
      const index = snapshot.find(pending.id)
      if (index >= 0 && index < layout.count) scrollToItem(pending.id, index, layout)
      else pendingFocus.current = null
    }
  })

  // The handlers tiles call, through one stable object so a tile re-renders only when its own props change.
  const onFilterCamera = list?.onFilterCamera
  const latest = useRef({ selection, selecting, onOpen, onToggleFavorite, onRetry, onFilterCamera, fetchRows })
  useEffect(() => {
    latest.current = { selection, selecting, onOpen, onToggleFavorite, onRetry, onFilterCamera, fetchRows }
  })
  const hasFavorite = !!onToggleFavorite
  const hasRetry = !!onRetry
  const actions = useMemo<TileActions>(
    () => ({
      activate(id: string, kind: ClickKind) {
        const l = latest.current
        if (kind === 'range') l.selection.extendTo(id, clickFrom.current)
        else if (kind === 'toggle' || l.selecting) l.selection.toggle(id)
        else l.onOpen(id)
      },
      check(id: string, kind: ClickKind) {
        const l = latest.current
        if (kind === 'range') l.selection.extendTo(id, clickFrom.current)
        else l.selection.toggle(id)
      },
      longPress: (id: string) => latest.current.selection.add(id),
      focus: (id: string) => setFocusId(id),
      favorite: hasFavorite ? (id: string) => latest.current.onToggleFavorite?.(id) : undefined,
      retry: hasRetry ? (id: string) => latest.current.onRetry?.(id) : undefined,
      reload: () => latest.current.fetchRows(),
      filterCamera: (model: string) => latest.current.onFilterCamera?.(model),
    }),
    [hasFavorite, hasRetry],
  )

  function focusIndex(index: number, extend: boolean, column: ColumnKey = focusColumn, from: string | null = null) {
    if (!layout || index < 0 || index >= snapshot.count) return
    const id = snapshot.idAt(index)
    setFocusId(id)
    if (isList) setListCell({ header: false, column })
    if (extend) selection.extendTo(id, from)
    const el = cellOf(id, column)
    if (el) {
      el.focus({ preventScroll: true })
      el.scrollIntoView?.({ block: 'nearest', inline: 'nearest' })
      return
    }
    scrollToItem(id, index, layout)
  }

  /** Not in the DOM: scroll its row to the middle of the viewport; the window follows and renders it. */
  function scrollToItem(id: string, index: number, at: LayoutResult) {
    pendingFocus.current = { id, layout: at }
    const grid = root.current
    if (!grid) return
    const row = at.tileRow[index]
    const gridTop = grid.getBoundingClientRect().top + window.scrollY
    const top = gridTop + at.rowTop[row] - window.innerHeight / 2 + at.rowHeight[row] / 2
    window.scrollTo({ top: Math.max(0, top), behavior: instant })
  }

  useEffect(() => {
    if (!focusRequest) return
    const at = snapshot.find(focusRequest.id)
    if (at >= 0) focusIndex(at, false)
    // Once per request.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focusRequest])

  // The focused item was removed (moved to the Trash, unfavorited in Favorites) or laid out again in another row (a
  // restore, a live insert): focus goes back to it, or to the one now in its place.
  useEffect(() => {
    const relaid = laidOut.current !== layout
    laidOut.current = layout
    const last = lastFocus.current
    if (!last?.el || last.el.isConnected) return
    // Focus in a dialog has not moved away: the photo stays owed until the dialog closes (`returnFocus`).
    const inDialog = !!document.activeElement?.closest('dialog')
    const elsewhere = !inDialog && document.activeElement && document.activeElement !== document.body
    if (elsewhere || (!relaid && !last.lost)) {
      last.el = null
      return
    }
    // The new rows may come a render or two after the layout: it stays owed until its tile is there.
    last.lost = true
    if (inDialog || !layout?.count || !snapshot.count) return
    // Gone from the list, or moved far off: the one now in its place.
    const at = last.movedAway ? -1 : snapshot.find(last.id)
    const id = snapshot.idAt(at >= 0 ? at : Math.min(last.index, snapshot.count - 1, layout.count - 1))
    const cell = cellOf(id, focusColumn)
    // The page stays where it is: the user may have scrolled, and the layout keeps its own anchor. But a photo that was
    // in view stays in view. (A shorter layout on the way to this one moves the page: the photo could now be so far
    // away that it is not drawn, and focus would never return.)
    const top = root.current?.getBoundingClientRect().top
    const away = last.onScreen && at >= 0 && at < layout.count && top !== undefined && !inView(layout, at, top)
    if (away && !cell) return scrollToItem(id, at, layout)
    cell?.focus({ preventScroll: true })
    if (away) cell?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' })
  })

  // Focus was left on the page (a dialog closed, its opener gone): the photo now where the last focused one was, or,
  // when that is not on screen, the first that is. A layout effect: the one asking may be an effect of the same update.
  useLayoutEffect(() =>
    onReturnFocus(() => {
      const grid = root.current
      if (!grid || !layout?.count || !snapshot.count) return false
      const gridTop = grid.getBoundingClientRect().top
      let cell: HTMLElement | null = null
      const last = lastFocus.current
      if (last) {
        const at = last.movedAway ? -1 : snapshot.find(last.id)
        const index = Math.min(at >= 0 ? at : last.index, snapshot.count - 1, layout.count - 1)
        if (inView(layout, index, gridTop)) cell = cellOf(snapshot.idAt(index))
      }
      for (let i = 0; !cell && i < Math.min(layout.count, snapshot.count); i++) {
        const top = gridTop + layout.rowTop[layout.tileRow[i]]
        if (top >= topInset() && top < window.innerHeight) cell = cellOf(snapshot.idAt(i))
      }
      cell?.focus({ preventScroll: true })
      return !!cell
    }),
  )

  /** What a drag or a move key on this item takes: the selection when the item is in it, else the item. */
  const takes = (id: string) => (selection.has(id) ? [...selection.ids] : [id])

  // A moved item keeps the focus where it lands (its tile is a new element in another row).
  const moved = useRef<{ id: string; layout: LayoutResult } | null>(null)
  useEffect(() => {
    const last = moved.current
    if (!last || !layout || layout === last.layout) return
    moved.current = null
    focusIndex(snapshot.find(last.id), false)
  })

  function reorder(ids: string[], before: string | null) {
    // The page stays where it is: the anchor is not to follow a photo that was moved away.
    if (seen.current) seen.current = { ...seen.current, anchor: null }
    onReorder?.(ids, before)
  }

  /** The move keys; true when the event was one of them. */
  function onMoveKey(e: KeyboardEvent<HTMLDivElement>): boolean {
    const step = MOVE_KEYS[e.key]
    if (!onReorder || !layout || !step || !e.shiftKey || !(e.ctrlKey || e.metaKey) || e.altKey) return false
    const id = (e.target as HTMLElement).closest<HTMLElement>('[data-index]')?.dataset.id
    if (!id) return false
    e.preventDefault()
    const ids = takes(id)
    const before = stepAnchor(snapshot.order(), new Set(ids), step)
    if (before !== undefined) {
      moved.current = { id, layout }
      reorder(ids, before)
    }
    return true
  }

  const dropMark = useRef<HTMLElement | null>(null)
  const clearDropMark = () => {
    delete dropMark.current?.dataset.drop
    dropMark.current = null
  }

  function onDragStart(e: DragEvent<HTMLDivElement>) {
    const id = (e.target as HTMLElement).closest?.<HTMLElement>('[data-index]')?.dataset.id
    if (!draggable || !id) return
    const ids = takes(id)
    const foreign = ids.filter((each) => {
      const at = snapshot.positionOf(each)
      return at >= 0 && snapshot.isForeign(at)
    })
    startPhotoDrag(e.target, e.dataTransfer, { ids, foreign })
  }

  /** The item under the pointer and which half of it, while photos are dragged over an ordered album. */
  function dropTarget(e: DragEvent<HTMLDivElement>) {
    const drag = onReorder ? photoDrag(e.dataTransfer) : null
    const cell = drag && (e.target as HTMLElement).closest<HTMLElement>('[data-index]')
    if (!drag || !cell) return null
    const box = cell.getBoundingClientRect()
    const after = isList ? e.clientY > box.top + box.height / 2 : e.clientX > box.left + box.width / 2
    return { drag, cell, index: Number(cell.dataset.index), after }
  }

  function onDragOver(e: DragEvent<HTMLDivElement>) {
    const target = dropTarget(e)
    if (!target) return
    e.preventDefault()
    e.dataTransfer.dropEffect = 'move'
    if (dropMark.current !== target.cell) clearDropMark()
    dropMark.current = target.cell
    target.cell.dataset.drop = target.after ? 'after' : 'before'
  }

  function onDrop(e: DragEvent<HTMLDivElement>) {
    const target = dropTarget(e)
    clearDropMark()
    if (!target) return
    e.preventDefault()
    const before = dropAnchor(snapshot.order(), new Set(target.drag.ids), target.index, target.after)
    if (before !== undefined) reorder(target.drag.ids, before)
  }

  const selectAll = () => (selection.count === snapshot.count && snapshot.count > 0 ? selection.clear() : selection.selectAll())

  function focusHeader(column: ColumnKey) {
    setListCell({ header: true, column })
    root.current?.querySelector<HTMLElement>(`[role="columnheader"][data-col="${column}"]`)?.focus()
  }

  /**
   * The list's keys (04 section 9): arrows move by cell, Home and End along the row (with Ctrl or Cmd, to the first
   * and last row), PageUp and PageDown a screen; Enter on a row opens it and on a header sorts; Alt with left or
   * right on a header resizes its column; Space selects, Shift extends.
   */
  function onListKeyDown(e: KeyboardEvent<HTMLDivElement>) {
    const target = e.target as HTMLElement
    const cell = target.closest<HTMLElement>('[data-col]')
    if (!cell || !layout || !list) return
    const column = cell.dataset.col as ColumnKey
    const at = columns.indexOf(column)
    const row = cell.closest<HTMLElement>('.list-row')
    const onCell = target === cell
    if (e.altKey) {
      if (row || column === 'select' || !matchCommand(e, ['listResize'])) return
      e.preventDefault()
      const measured = cell.getBoundingClientRect().width || widthOf(list.prefs, column as 'name')
      const width = clampWidth(measured + (e.key === 'ArrowRight' ? RESIZE_STEP : -RESIZE_STEP))
      return list.onPrefs((p) => ({ ...p, widths: { ...p.widths, [column]: width } }))
    }
    if (matchCommand(e, ['listCell'])) {
      e.preventDefault()
      const next =
        e.key === 'Home' ? columns[0]! : e.key === 'End' ? columns.at(-1)! : columns[Math.max(0, Math.min(columns.length - 1, at + (e.key === 'ArrowRight' ? 1 : -1)))]!
      return row ? focusIndex(Number(row.dataset.index), false, next) : focusHeader(next)
    }
    if (!row) {
      if (onCell && matchCommand(e, ['listSort'])) {
        e.preventDefault()
        if (column === 'select') return selectAll()
        const next = nextSort(column, list.sort)
        if (next) list.onSort(next)
      } else if (matchCommand(e, ['listRow', 'gridPage']) && (e.key === 'ArrowDown' || e.key === 'PageDown')) {
        e.preventDefault()
        const el = root.current!
        focusIndex(anchorAt(layout, snapshot, -el.getBoundingClientRect().top)?.index ?? 0, false, column)
      }
      return
    }
    const index = Number(row.dataset.index)
    const id = row.dataset.id!
    const command = matchCommand(e, ['listOpen', 'toggle', 'extend', 'listRow', 'gridEnds', 'gridPage'])
    if (!command) return
    if (command === 'listOpen' || command === 'toggle' || (command === 'extend' && e.key === ' ')) {
      // A control inside the cell that has focus keeps its own keys.
      if (!onCell) return
      e.preventDefault()
      if (command !== 'listOpen') return command === 'extend' ? selection.extendTo(id) : selection.toggle(id)
      if (column === 'select' || selecting) return selection.toggle(id)
      const link = column === 'camera' ? cell.querySelector<HTMLElement>('.list-link') : null
      return link ? link.click() : onOpen(id)
    }
    const page = Math.max(1, Math.floor((window.innerHeight - topInset() - layout.options.headerHeight) / (layout.rowHeight[0] || 48)))
    const last = snapshot.count - 1
    const to =
      e.key === 'ArrowUp' ? index - 1
      : e.key === 'ArrowDown' ? index + 1
      : e.key === 'PageUp' ? Math.max(0, index - page)
      : e.key === 'PageDown' ? Math.min(last, index + page)
      : e.key === 'Home' ? 0
      : e.key === 'End' ? last
      : null
    if (to === null) return
    e.preventDefault()
    if (to < 0) return focusHeader(column)
    if (to !== index && to <= last) focusIndex(to, command === 'extend', column, id)
  }

  function onKeyDown(e: KeyboardEvent<HTMLDivElement>) {
    if (onMoveKey(e)) return
    if (isList) return onListKeyDown(e)
    const target = e.target as HTMLElement
    const cell = target.closest<HTMLElement>('[role="gridcell"][data-index]')
    if (!cell || !layout) return
    const id = cell.dataset.id!
    // The cell's position in the layout being shown.
    const index = Number(cell.dataset.index)
    const onTile = target === cell
    const command = matchCommand(e, ['open', 'toggle', 'extend', 'gridMove', 'gridRowEnds', 'gridEnds', 'gridPage', 'gridGroup'])
    if (!command) return
    // Enter and Space on a button inside the tile are the button's.
    if (command === 'open' || command === 'toggle' || (command === 'extend' && e.key === ' ')) {
      if (!onTile) return
      e.preventDefault()
      if (command === 'extend') return selection.extendTo(id)
      return command === 'toggle' || selecting ? selection.toggle(id) : onOpen(id)
    }
    e.preventDefault()
    const to = moveInLayout(layout, index, e.key as GridKey, {
      toEnds: e.ctrlKey || e.metaKey,
      byGroup: command === 'gridGroup',
      pageHeight: window.innerHeight - topInset(),
    })
    if (to !== index) focusIndex(to, command === 'extend', focusColumn, id)
  }

  const rows = layout ? layout.rowTop.length : 0
  const groups = layout ? layout.groupKey.length : 0
  return (
    <ThumbLoaderProvider value={loader}>
      {/* Its room is kept while the photos load, so they come in where the skeleton is. */}
      <div className={cx('timeline-tools', !layout && 'is-waiting')}>{toolbar}</div>
      {!layout && <Loading shape="timeline" label={t('library.loading')} />}
      <div className="timeline-frame">
        <div
          ref={root}
          role="grid"
          aria-label={label}
          aria-multiselectable="true"
          aria-rowcount={isList ? snapshot.count + 1 : mode === 'flat' ? rows : rows + groups}
          aria-colcount={isList ? columns.length : undefined}
          aria-busy={!layout || data.pending || undefined}
          className={cx(
            'timeline',
            isList ? 'timeline--list' : `timeline--${mode}`,
            style === 'bento' && 'timeline--bento',
            isList && narrow && 'timeline--narrow',
            isList && list.prefs.compact && !narrow && 'timeline--compact',
            selecting && 'is-selecting',
            data.pending && 'is-stale',
          )}
          style={{
            height: layout ? layout.totalHeight : undefined,
            ...(isList ? ({ '--list-columns': gridTemplate(list.prefs, listData) } as CSSProperties) : null),
          }}
          data-count={snapshot.count}
          data-view={style}
          onKeyDown={onKeyDown}
          onPointerDownCapture={() => (clickFrom.current = lastFocus.current?.id ?? null)}
          onDragStart={onDragStart}
          onDragOver={onDragOver}
          onDragLeave={(e) => {
            if (!e.currentTarget.contains(e.relatedTarget as Node | null)) clearDropMark()
          }}
          onDrop={onDrop}
          onDragEnd={() => {
            clearDropMark()
            endPhotoDrag()
          }}
          onFocus={(e) => {
            const item = (e.target as HTMLElement).closest<HTMLElement>('[data-index]')
            if (item?.dataset.id) lastFocus.current = { id: item.dataset.id, index: Number(item.dataset.index), el: e.target as HTMLElement }
            const cell = isList ? (e.target as HTMLElement).closest<HTMLElement>('[data-col]') : null
            if (cell) setListCell({ header: !cell.closest('.list-row'), column: cell.dataset.col as ColumnKey })
          }}
        >
          {isList && layout && (
            <>
              <ListHeader
                columns={columns}
                prefs={list.prefs}
                onPrefs={list.onPrefs}
                sort={list.sort}
                onSort={list.onSort}
                focused={listCell.header ? focusColumn : null}
                selected={selection.count === 0 ? 'none' : selection.count === snapshot.count ? 'all' : 'some'}
                onSelectAll={selectAll}
                height={layout.options.headerHeight}
              />
              {view.flatMap(({ rows: listRows }) =>
                listRows.map((r) => {
                  const i = layout.rowFirst[r]
                  const id = snapshot.idAt(i)
                  return (
                    <ListRow
                      key={id}
                      id={id}
                      index={i}
                      top={layout.rowTop[r]}
                      height={layout.rowHeight[r]}
                      columns={columns}
                      color={snapshot.colors[i]}
                      flags={snapshot.flags[i]}
                      durationMs={snapshot.durations[i]}
                      date={uploaded ? '' : tileDate(snapshot.keys[i])}
                      photo={store.photo(id)}
                      rowFailed={store.photoState(id) === 'failed'}
                      selected={selection.has(id)}
                      focused={!listCell.header && id === tabStop ? focusColumn : null}
                      canFavorite={hasFavorite}
                      draggable={draggable}
                      actions={actions}
                      onFilterCamera={actions.filterCamera!}
                    />
                  )
                }),
              )}
            </>
          )}
          {layout &&
            !isList &&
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
                draggable={draggable}
                selectLabel={named ? named.select : mode === 'month' ? t('timeline.selectMonth') : t('timeline.selectDay')}
                label={label}
                nameOf={named?.name}
                uploaded={uploaded}
                groupAction={mode === 'day' ? groupAction : undefined}
              />
            ))}
        </div>
        {layout && !named && layout.count > 0 && layout.monthKey.length > 0 && <Scrubber layout={layout} grid={root} topInset={topInset} />}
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
  draggable: boolean
  selectLabel: string
  /** The grid's name: a flat layout (no headers) has one row group, named by it. */
  label: string
  nameOf?: (firstId: string) => string
  uploaded: boolean
  groupAction?: (group: TimelineDay) => ReactNode
}

/**
 * One day, month or year: a `rowgroup` labelled by its sticky header (a row with the date as its `rowheader` and,
 * in day and month mode, a "Select day" checkbox that selects every item of the group, loaded or not), then its rows.
 */
function TimelineGroup({ id, layout, snapshot, group, rows, selection, tabStop, actions, store, canFavorite, draggable, selectLabel, label, nameOf, uploaded, groupAction }: GroupProps) {
  const { t } = useTranslation()
  const mode = layout.options.mode
  const key = layout.groupKey[group]
  const start = layout.groupStart[group]
  const count = layout.groupCount[group]
  const top = layout.groupTop[group]
  const headerId = `${id}h`
  const flat = mode === 'flat'
  const dateText = mode === 'flat' ? '' : nameOf ? nameOf(snapshot.idAt(start)) : uploaded ? t('timeline.uploadedOn', { date: groupLabel(key, mode) }) : groupLabel(key, mode)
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
      <div role="row" className={cx('timeline-header', groupAction && layout.options.headerHeight === TWO_LINE_HEADER && 'timeline-header--two')} style={{ height: layout.options.headerHeight }} aria-rowindex={layout.groupFirstRow[group] + group + 1}>
        <div role="rowheader" id={headerId} className="timeline-header__label">
          <span className="timeline-header__date">{dateText}</span>
          {mode !== 'day' && <span className="timeline-header__count"> · {t('timeline.items', { count })}</span>}
        </div>
        {groupAction && (
          <div role="gridcell" className="timeline-header__action">
            {groupAction({ key, label: dateText, count, ids })}
          </div>
        )}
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
              height={layout.tileHeight[i]}
              bento={layout.options.style === 'bento'}
              color={snapshot.colors[i]}
              flags={snapshot.flags[i]}
              durationMs={snapshot.durations[i]}
              date={tileDate(snapshot.keys[i])}
              photo={store.photo(tileId)}
              rowFailed={store.photoState(tileId) === 'failed'}
              selected={selection.has(tileId)}
              tabbable={tileId === tabStop}
              canFavorite={canFavorite}
              draggable={draggable}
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
