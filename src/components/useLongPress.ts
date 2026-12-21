import { useEffect, useRef, type MouseEvent, type PointerEvent } from 'react'

/** A touch held this long selects the tile (and starts selection mode). */
export const LONG_PRESS_MS = 500
/** Moving the finger further than this (px) is a scroll, not a long press. */
const LONG_PRESS_SLOP = 10

/**
 * Long press on touch and pen: selecting the tile after `LONG_PRESS_MS` unless the finger moved, and swallowing the
 * click (and the context menu) that would otherwise follow.
 */
export function useLongPress(onLongPress: () => void) {
  const press = useRef<{ timer: ReturnType<typeof setTimeout> | undefined; x: number; y: number; fired: boolean } | null>(null)
  useEffect(() => () => clearTimeout(press.current?.timer), [])
  const stop = () => {
    if (press.current) {
      clearTimeout(press.current.timer)
      press.current.timer = undefined
    }
  }
  return {
    onPointerDown(e: PointerEvent<HTMLElement>) {
      clearTimeout(press.current?.timer)
      press.current = null
      if (e.pointerType === 'mouse' || !e.isPrimary) return
      const state = { x: e.clientX, y: e.clientY, fired: false, timer: undefined as ReturnType<typeof setTimeout> | undefined }
      state.timer = setTimeout(() => {
        state.timer = undefined
        state.fired = true
        onLongPress()
      }, LONG_PRESS_MS)
      press.current = state
    },
    onPointerMove(e: PointerEvent<HTMLElement>) {
      const p = press.current
      if (p?.timer !== undefined && Math.hypot(e.clientX - p.x, e.clientY - p.y) > LONG_PRESS_SLOP) stop()
    },
    onPointerUp: stop,
    onPointerCancel: stop,
    onClickCapture(e: MouseEvent<HTMLElement>) {
      if (!press.current?.fired) return
      press.current = null
      e.preventDefault()
      e.stopPropagation()
    },
    onContextMenu(e: MouseEvent<HTMLElement>) {
      if (press.current) e.preventDefault()
    },
  }
}
