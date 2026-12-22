/**
 * Whether an export is being downloaded. The shell keeps the tab open for it on every page; the export code itself
 * loads only on the export page.
 */
let busy = false
const listeners = new Set<() => void>()

export const exportActivity = {
  get: () => busy,
  set(value: boolean) {
    if (value === busy) return
    busy = value
    for (const listener of [...listeners]) listener()
  },
  subscribe(listener: () => void) {
    listeners.add(listener)
    return () => void listeners.delete(listener)
  },
}
