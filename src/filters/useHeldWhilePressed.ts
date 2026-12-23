import { useEffect, useLayoutEffect, useRef, useState } from 'react'

/** A press that has not become a click by then is not going to (a drag, a long press). */
const CLICK_WAIT_MS = 400

/**
 * `value`, except while a pointer is down: it stays what it was when the press began until the press has become its
 * click. For what decides where the rows of a list are: a row that moves under a finger loses the tap.
 */
export function useHeldWhilePressed<T>(value: T, active: boolean): T {
  const [held, setHeld] = useState<{ value: T } | null>(null)
  const latest = useRef(value)
  useLayoutEffect(() => {
    latest.current = value
  })
  useEffect(() => {
    if (!active) return
    let timer: number | undefined
    const letGo = (after: number) => {
      clearTimeout(timer)
      timer = window.setTimeout(() => setHeld(null), after)
    }
    const press = () => {
      clearTimeout(timer)
      setHeld((h) => h ?? { value: latest.current })
    }
    const lift = () => letGo(CLICK_WAIT_MS)
    const done = () => letGo(0)
    const events = [
      ['pointerdown', press],
      ['pointerup', lift],
      ['pointercancel', done],
      ['click', done],
    ] as const
    for (const [type, on] of events) window.addEventListener(type, on, true)
    return () => {
      for (const [type, on] of events) window.removeEventListener(type, on, true)
      clearTimeout(timer)
      setHeld(null)
    }
  }, [active])
  return held ? held.value : value
}
