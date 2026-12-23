// Comes back by itself: once anything answers again, load the page that was asked for. A HEAD request is not one the
// worker (sw.js) answers, so this asks the network.
let asking = false

async function comeBack() {
  if (asking) return
  asking = true
  try {
    const answer = await fetch('/manifest.webmanifest', { method: 'HEAD', cache: 'no-store' })
    if (answer.ok) location.reload()
  } catch {
    // Still no connection.
  }
  asking = false
}

window.addEventListener('online', comeBack)
document.addEventListener('visibilitychange', comeBack)
setInterval(comeBack, 5000)
