import { useEffect, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent, type PointerEvent, type RefObject } from 'react'
import { useTranslation } from 'react-i18next'
import type { LayoutResult } from '../timeline/layout'
import { monthLabel } from '../timeline/labels'
import { monthAtY } from '../timeline/viewport'
import { cx } from '../ui/cx'

type Props = {
  layout: LayoutResult
  /** The timeline's grid element: its top on the page is where position 0 of the layout is. */
  grid: RefObject<HTMLElement | null>
  /** Height of what covers the top of the viewport (the top bar), so a jump puts the month just below it. */
  topInset: () => number
}

/** Labels closer than this (px) on the track would overlap; the later one is left out. */
const LABEL_GAP = 18
/** Month ticks closer than this are drawn once. */
const TICK_GAP = 3

/**
 * The scrubber (04-browse-sort-filter.md section 3.2): a track on the right edge with a label per year and a tick per
 * month, spaced by scroll height, so a month with many photos takes more track. Dragging or clicking jumps there at
 * once (the grid shows placeholders while it moves, since the thumbnail queue pauses on fast scrolling), with a
 * bubble saying the month. It is a keyboard `slider`: up and down move a month, PageUp and PageDown a year, Home and
 * End to the ends; `aria-valuetext` is the month and year. It reads the layout's month table, so it shows exactly the
 * filtered set (an album, Favorites). On small screens it is a thin track that labels only while it is dragged.
 */
export function Scrubber({ layout, grid, topInset }: Props) {
  const { t } = useTranslation()
  const track = useRef<HTMLDivElement>(null)
  const thumb = useRef<HTMLDivElement>(null)
  const [height, setHeight] = useState(0)
  const [currentState, setCurrent] = useState(0)
  // The month in view; a new layout (another filter) may have fewer months until the scroll update catches up.
  const current = Math.max(0, Math.min(currentState, layout.monthKey.length - 1))
  const [bubble, setBubble] = useState<{ y: number; text: string } | null>(null)
  const dragging = useRef(false)
  const frame = useRef(0)
  const months = layout.monthKey.length
  const total = layout.totalHeight

  useLayoutEffect(() => {
    const el = track.current
    if (!el) return
    const measure = () => setHeight(el.clientHeight)
    measure()
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(measure)
    observer.observe(el)
    return () => observer.disconnect()
  }, [])

  const gridTop = () => (grid.current ? grid.current.getBoundingClientRect().top + window.scrollY : 0)
  /** The layout position at the top of the viewport (below the top bar). */
  const position = () => window.scrollY + topInset() - gridTop()

  // The thumb follows the scroll position (set directly, no render per frame); the slider's value follows the month.
  useEffect(() => {
    let scheduled = 0
    let shown = -1
    const update = () => {
      scheduled = 0
      const p = Math.max(0, Math.min(total, position()))
      // Whole pixels: over 100 000 items a screen of scrolling moves the thumb by a fraction of a pixel, and
      // repainting it every frame for that costs Firefox several milliseconds a frame.
      const y = total > 0 ? Math.round((p / total) * height) : 0
      if (thumb.current && y !== shown) {
        shown = y
        thumb.current.style.transform = `translateY(${y}px)`
      }
      // (A pixel's slack: a jump lands on a month's first row, and scroll positions are rounded to device pixels.)
      setCurrent(months ? monthAtY(layout, Math.min(total, p + 2)) : 0)
    }
    const onScroll = () => {
      if (!scheduled) scheduled = requestAnimationFrame(update)
    }
    update()
    window.addEventListener('scroll', onScroll, { passive: true })
    window.addEventListener('resize', onScroll)
    return () => {
      cancelAnimationFrame(scheduled)
      window.removeEventListener('scroll', onScroll)
      window.removeEventListener('resize', onScroll)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [layout, height])

  useEffect(() => () => cancelAnimationFrame(frame.current), [])

  const marks = useMemo(() => {
    const years: { y: number; label: string; key: number }[] = []
    const ticks: number[] = []
    if (!height || total <= 0) return { years, ticks }
    let lastLabel = Number.NEGATIVE_INFINITY
    let lastTick = Number.NEGATIVE_INFINITY
    for (let m = 0; m < months; m++) {
      const y = (layout.monthTop[m] / total) * height
      const year = Math.floor(layout.monthKey[m] / 12)
      if ((m === 0 || Math.floor(layout.monthKey[m - 1] / 12) !== year) && y - lastLabel >= LABEL_GAP) {
        years.push({ y, label: String(year), key: m })
        lastLabel = y
      }
      if (y - lastTick >= TICK_GAP) {
        ticks.push(y)
        lastTick = y
      }
    }
    return { years, ticks }
  }, [layout, height, months, total])

  function scrollToPosition(p: number) {
    window.scrollTo({ top: Math.max(0, gridTop() + p - topInset()), behavior: 'instant' as ScrollBehavior })
  }

  function jumpToMonth(m: number) {
    const to = Math.max(0, Math.min(months - 1, m))
    setCurrent(to)
    scrollToPosition(layout.monthTop[to])
  }

  /** Where the pointer is on the track, as a layout position, with the bubble's text. */
  function at(clientY: number) {
    const box = track.current!.getBoundingClientRect()
    const y = Math.max(0, Math.min(box.height, clientY - box.top))
    const p = box.height > 0 ? (y / box.height) * total : 0
    const m = monthAtY(layout, p)
    return { y, p, text: months ? monthLabel(layout.monthKey[m], true) : '' }
  }

  function drag(clientY: number) {
    const point = at(clientY)
    setBubble({ y: point.y, text: point.text })
    cancelAnimationFrame(frame.current)
    // At most one jump per frame while dragging.
    frame.current = requestAnimationFrame(() => scrollToPosition(point.p))
  }

  function onPointerDown(e: PointerEvent<HTMLDivElement>) {
    if (e.button !== 0) return
    e.preventDefault()
    dragging.current = true
    e.currentTarget.setPointerCapture?.(e.pointerId)
    e.currentTarget.focus({ preventScroll: true })
    // A click jumps at once (no frame of delay).
    const point = at(e.clientY)
    setBubble({ y: point.y, text: point.text })
    scrollToPosition(point.p)
  }

  function onPointerMove(e: PointerEvent<HTMLDivElement>) {
    if (dragging.current) return drag(e.clientY)
    if (e.pointerType === 'mouse') {
      const point = at(e.clientY)
      setBubble({ y: point.y, text: point.text })
    }
  }

  function onPointerEnd(e: PointerEvent<HTMLDivElement>) {
    if (dragging.current) {
      dragging.current = false
      e.currentTarget.releasePointerCapture?.(e.pointerId)
    }
    setBubble(null)
  }

  function onPointerLeave() {
    if (!dragging.current) setBubble(null)
  }

  function onKeyDown(e: KeyboardEvent<HTMLDivElement>) {
    if (e.altKey || e.ctrlKey || e.metaKey || !months) return
    const key = layout.monthKey[current]
    let to: number
    switch (e.key) {
      case 'ArrowUp':
      case 'ArrowRight':
        to = current - 1
        break
      case 'ArrowDown':
      case 'ArrowLeft':
        to = current + 1
        break
      case 'PageUp': {
        // A year up the track: the furthest month within twelve of this one (months are newest first, or oldest
        // first in a date-taken-ascending order).
        to = current
        while (to > 0 && Math.abs(layout.monthKey[to - 1] - key) <= 12) to--
        if (to === current) to = current - 1
        break
      }
      case 'PageDown': {
        to = current
        while (to < months - 1 && Math.abs(layout.monthKey[to + 1] - key) <= 12) to++
        if (to === current) to = current + 1
        break
      }
      case 'Home':
        to = 0
        break
      case 'End':
        to = months - 1
        break
      default:
        return
    }
    e.preventDefault()
    jumpToMonth(to)
  }

  const valueText = months ? monthLabel(layout.monthKey[current]) : ''
  return (
    <div className={cx('scrubber', bubble && 'is-active')}>
      <div
        ref={track}
        className="scrubber__track"
        role="slider"
        tabIndex={0}
        aria-label={t('timeline.scrubber')}
        aria-orientation="vertical"
        aria-valuemin={0}
        aria-valuemax={Math.max(0, months - 1)}
        aria-valuenow={Math.max(0, months - 1 - current)}
        aria-valuetext={valueText}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerEnd}
        onPointerCancel={onPointerEnd}
        onPointerLeave={onPointerLeave}
        onKeyDown={onKeyDown}
      >
        <div className="scrubber__marks" aria-hidden="true">
          {marks.ticks.map((y, i) => (
            <span key={i} className="scrubber__tick" style={{ transform: `translateY(${y}px)` }} />
          ))}
          {marks.years.map((year) => (
            <span key={year.key} className="scrubber__year" style={{ transform: `translateY(${year.y}px)` }}>
              {year.label}
            </span>
          ))}
        </div>
        <div ref={thumb} className="scrubber__thumb" aria-hidden="true" />
        {bubble && (
          <div className="scrubber__bubble" aria-hidden="true" style={{ transform: `translateY(${bubble.y}px)` }}>
            {bubble.text}
          </div>
        )}
      </div>
    </div>
  )
}
