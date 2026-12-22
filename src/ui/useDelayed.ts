import { useEffect, useState } from 'react'

/** Shorter waits than this show no indicator: one that flashes by says nothing. */
export const INDICATOR_DELAY_MS = 250

/** True once `active` has been true for `ms` without a break. */
export function useDelayed(active: boolean, ms = INDICATOR_DELAY_MS): boolean {
  const [due, setDue] = useState(false)
  useEffect(() => {
    if (!active) return
    const timer = setTimeout(() => setDue(true), ms)
    return () => {
      clearTimeout(timer)
      setDue(false)
    }
  }, [active, ms])
  return active && due
}
