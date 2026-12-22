/**
 * Whether an export is being downloaded or an import is running. The shell keeps the tab open for them on every page;
 * their code itself loads only on their pages.
 */
type Transfer = 'export' | 'import'

const busy = new Set<Transfer>()
const listeners = new Set<() => void>()

export const transferActivity = {
  get: () => busy.size > 0,
  set(transfer: Transfer, active: boolean) {
    if (busy.has(transfer) === active) return
    if (active) busy.add(transfer)
    else busy.delete(transfer)
    for (const listener of [...listeners]) listener()
  },
  subscribe(listener: () => void) {
    listeners.add(listener)
    return () => void listeners.delete(listener)
  },
}
