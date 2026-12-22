/** Whether the shortcut dialog is open: `?`, the page's button and the account page all open the same one. */
import { useSyncExternalStore } from 'react'

let open = false
const listeners = new Set<() => void>()

export function setShortcutsHelp(next: boolean) {
  open = next
  listeners.forEach((l) => l())
}

const subscribe = (listener: () => void) => {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

export const useShortcutsHelp = () => useSyncExternalStore(subscribe, () => open)
