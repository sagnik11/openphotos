/**
 * Uploads that wait for a new sign-in. When the session ends, the app shell goes and the sign-in page comes, but only
 * this page has the files: a browser cannot store them. The engine is kept here, stopped, until the same person is
 * back. For anybody else, and after signing out on purpose, it is let go.
 */
import type { UploadEngine } from './engine'

let kept: { userId: string; engine: UploadEngine } | null = null
let signedOut = false
const listeners = new Set<() => void>()

const warn = (event: BeforeUnloadEvent) => {
  event.preventDefault()
  event.returnValue = ''
}

function set(next: typeof kept) {
  if (typeof window !== 'undefined') {
    if (next) window.addEventListener('beforeunload', warn)
    else window.removeEventListener('beforeunload', warn)
  }
  kept = next
  for (const listener of [...listeners]) listener()
}

/** The engine that waits for this person, if there is one. */
export const keptFor = (userId: string | null): UploadEngine | null =>
  kept !== null && kept.userId === userId ? kept.engine : null

/** The engine is in use (again), by the person who is signed in now. Whatever else was kept is let go. */
export function takeOver(engine: UploadEngine) {
  signedOut = false
  if (kept) {
    if (kept.engine !== engine) kept.engine.dispose()
    set(null)
  }
  engine.setSignedIn(true)
}

/** The app shell is gone. Keeps the engine if there are files left to send. */
export function keepForSignIn(userId: string, engine: UploadEngine) {
  engine.setSignedIn(false)
  if (signedOut || !engine.hasWork()) engine.dispose()
  else set({ userId, engine })
}

/** The person is signing out on purpose: their files do not wait for the next one. */
export function letGo() {
  signedOut = true
  if (kept) {
    kept.engine.dispose()
    set(null)
  }
}

export const subscribeKept = (listener: () => void) => {
  listeners.add(listener)
  return () => void listeners.delete(listener)
}
export const uploadsWait = () => kept !== null
