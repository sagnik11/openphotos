// The OpenPhotos service worker. It does one thing: when a page cannot be fetched at all, it shows the offline page
// (public/offline.html) instead of the browser's error.
//
// It keeps only the files of that page. The app itself (index.html and /assets/) is never stored or answered
// here, so after a deploy no tab or installed app can be held on old files or get a mix of old and new ones.
// It never touches /api: sign-in, uploads, video ranges, the live event stream and downloads go to the network as if
// there were no worker, and no photo, thumbnail, name or answer of the server is ever stored. The same goes for /mcp
// and /.well-known/, where connected apps ask.
//
// TO SWITCH THE WORKER OFF FOR EVERYONE: set ENABLED to false and deploy. Browsers fetch this file again on the next
// visit; it then removes its cache and unregisters itself. Never delete this file instead: a browser that gets a 404
// keeps the old worker.
const ENABLED = true

// A hash of the offline page's files; src/pwa/worker.test.ts says what to write here after changing one.
const VERSION = 'a410aec8'
const CACHE = `openphotos-offline-${VERSION}`
const FILES = ['/offline.html', '/offline.js', '/theme.js', '/favicon.svg']

self.addEventListener('install', (event) => {
  // Nothing of the app depends on the worker's version, so a new one takes over at once.
  self.skipWaiting()
  if (!ENABLED) return
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(FILES.map((file) => new Request(file, { cache: 'reload' })))))
})

self.addEventListener('activate', (event) => {
  event.waitUntil(
    (async () => {
      const names = await caches.keys()
      await Promise.all(names.filter((name) => name.startsWith('openphotos-') && !(ENABLED && name === CACHE)).map((name) => caches.delete(name)))
      if (ENABLED) await self.clients.claim()
      else await self.registration.unregister()
    })(),
  )
})

// Whatever does not get respondWith() here is fetched by the browser itself, untouched.
self.addEventListener('fetch', (event) => {
  const { request } = event
  if (!ENABLED || request.method !== 'GET') return
  const url = new URL(request.url)
  if (url.origin !== self.location.origin || /^\/(api|mcp|\.well-known)(\/|$)/i.test(url.pathname)) return
  if (request.mode === 'navigate') event.respondWith(fromNetwork(request, '/offline.html'))
  else if (FILES.includes(url.pathname)) event.respondWith(fromNetwork(request, url.pathname))
})

/** The network's answer, whatever its status; the stored file only when there is none. */
async function fromNetwork(request, fallback) {
  try {
    return await fetch(request)
  } catch (error) {
    const stored = await caches.match(fallback, { cacheName: CACHE })
    if (stored) return stored
    throw error
  }
}
