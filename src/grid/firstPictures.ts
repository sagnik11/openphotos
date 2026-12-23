/**
 * The first pictures of a library that opens come before everything the first screen can do without (the filter counts,
 * the storage meter): those requests compete with them for the server and for its connections to the database.
 */

/** Nothing waits longer than this (a page without pictures, or pictures that take long), and after it nothing waits. */
export const FIRST_PICTURES_MS = 4_000

let shown = false
const waiting = new Set<() => void>()

/** The thumbnails near the viewport are there, or there is nothing to wait for. Stays so until the user signs out. */
export function picturesShown() {
  shown = true
  const runs = [...waiting]
  waiting.clear()
  for (const run of runs) run()
}

/** Runs `run` once the first pictures are there: at once when they are. Returns what cancels it. */
export function afterFirstPictures(run: () => void): () => void {
  if (shown) {
    run()
    return () => {}
  }
  const once = () => {
    clearTimeout(timer)
    run()
  }
  const timer = setTimeout(picturesShown, FIRST_PICTURES_MS)
  waiting.add(once)
  return () => {
    clearTimeout(timer)
    waiting.delete(once)
  }
}

/** The user signed out: the first pictures of whoever signs in next come first again. */
export function forgetPictures() {
  shown = false
}
