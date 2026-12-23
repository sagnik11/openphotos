/**
 * Registers public/sw.js, which only shows an offline page when the app cannot be fetched (see the file). Only in a
 * built app: the dev server's pages change under it. `updateViaCache: 'none'`: the browser asks the server for the
 * worker's file, not its own HTTP cache, so a changed or switched-off worker arrives on the next visit.
 */
export function registerWorker() {
  if (!import.meta.env.PROD || !('serviceWorker' in navigator)) return
  window.addEventListener('load', () => {
    // Refused in a private window or by a policy: the app works the same without it.
    navigator.serviceWorker.register('/sw.js', { updateViaCache: 'none' }).catch(() => {})
  })
}
