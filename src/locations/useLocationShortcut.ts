import { useEffect, useRef } from 'react'
import { isTextEntry } from '../selection/selection'

/** L opens "Set location" for the selection (OP-047). Never while typing or with a dialog open. */
export function useLocationShortcut(enabled: boolean, open: () => void) {
  const latest = useRef(open)
  useEffect(() => {
    latest.current = open
  })
  useEffect(() => {
    if (!enabled) return
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.repeat || e.ctrlKey || e.metaKey || e.altKey || e.key.toLowerCase() !== 'l' || isTextEntry(e.target)) return
      if (document.querySelector('dialog[open]')) return
      e.preventDefault()
      latest.current()
    }
    document.addEventListener('keydown', onKeyDown)
    return () => document.removeEventListener('keydown', onKeyDown)
  }, [enabled])
}
