import { createHash } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it, vi } from 'vitest'

// public/sw.js is run here as it ships, with a stand-in for the worker's globals.

const read = (file: string) => readFileSync(resolve(process.cwd(), 'public', file))
const source = read('sw.js').toString()
const ORIGIN = 'https://photos.example'

type Listener = (event: { waitUntil?: (p: Promise<unknown>) => void; request?: unknown; respondWith?: (r: Promise<unknown>) => void }) => void

function start(code: string, cacheNames: string[] = []) {
  const listeners: Record<string, Listener> = {}
  const stored: string[] = []
  const cache = { addAll: async (requests: Request[]) => void stored.push(...requests.map((r) => new URL(r.url).pathname)) }
  const caches = {
    open: vi.fn(async (name: string) => (cacheNames.push(name), cache)),
    keys: async () => [...cacheNames],
    delete: vi.fn(async (name: string) => cacheNames.splice(cacheNames.indexOf(name), 1).length > 0),
    match: vi.fn(async (path: string) => `stored ${path}`),
  }
  const self = {
    location: new URL(ORIGIN),
    addEventListener: (type: string, listener: Listener) => (listeners[type] = listener),
    skipWaiting: vi.fn(),
    clients: { claim: vi.fn() },
    registration: { unregister: vi.fn() },
  }
  const fetch = vi.fn(async (_request: unknown): Promise<unknown> => 'from the network')
  const Absolute = class extends Request {
    constructor(path: string, init?: RequestInit) {
      super(new URL(path, ORIGIN), init)
    }
  }
  new Function('self', 'caches', 'fetch', 'Request', code)(self, caches, fetch, Absolute)

  const run = async (type: 'install' | 'activate') => {
    let done: Promise<unknown> = Promise.resolve()
    listeners[type]({ waitUntil: (p) => (done = p) })
    await done
  }
  /** What the worker answers, or undefined when it leaves the request to the browser. */
  const ask = (path: string, { method = 'GET', mode = 'cors' } = {}) => {
    let answer: Promise<unknown> | undefined
    listeners.fetch({ request: { method, mode, url: new URL(path, ORIGIN).href }, respondWith: (p) => (answer = p) })
    return answer
  }
  return { self, caches, fetch, stored, cacheNames, run, ask }
}

describe('the service worker', () => {
  it('stores the offline page and nothing else', async () => {
    const worker = start(source)
    await worker.run('install')
    expect(worker.stored).toEqual(['/offline.html', '/offline.js', '/theme.js', '/favicon.svg'])
    expect(worker.self.skipWaiting).toHaveBeenCalled()
  })

  it('removes the caches of earlier versions, and only its own', async () => {
    const worker = start(source, ['openphotos-offline-old', 'someone-else'])
    await worker.run('install')
    await worker.run('activate')
    expect(worker.cacheNames).toEqual(['someone-else', expect.stringMatching(/^openphotos-offline-(?!old)/)])
    expect(worker.self.clients.claim).toHaveBeenCalled()
  })

  it('leaves everything of the server and of the app to the browser', () => {
    const worker = start(source)
    const passed = [
      ['/api/auth/sign-in/email', { method: 'POST' }],
      ['/api/uploads/u1/parts/1', { method: 'PUT' }],
      ['/api/uploads/u1', {}],
      ['/api/assets/a1/original', {}], // video ranges
      ['/api/assets/a1/original?download=1', { mode: 'navigate' }], // a download
      ['/api/downloads/d1', { mode: 'navigate' }],
      ['/API/health', { mode: 'navigate' }],
      ['/api/events', {}],
      ['/api/agents/files/abc', { mode: 'navigate' }], // a file lent to a connected app
      ['/api/auth/oauth2/authorize?client_id=x', { mode: 'navigate' }],
      ['/mcp', { mode: 'navigate' }],
      ['/.well-known/oauth-protected-resource/mcp', { mode: 'navigate' }],
      ['/api/assets/a1/thumb', { mode: 'no-cors' }],
      ['/assets/index-abc123.js', { mode: 'no-cors' }],
      ['/index.html', {}],
      ['/sw.js', {}],
      ['/manifest.webmanifest', { method: 'HEAD' }],
      ['/', { method: 'POST', mode: 'navigate' }],
      ['https://tiles.example/', { mode: 'navigate' }],
    ] as const
    for (const [path, options] of passed) expect(worker.ask(path, options), path).toBeUndefined()
    expect(worker.fetch).not.toHaveBeenCalled()
  })

  it('answers a page from the network, whatever the status, and with the offline page only without one', async () => {
    const worker = start(source)
    await expect(worker.ask('/account', { mode: 'navigate' })).resolves.toBe('from the network')
    expect(worker.caches.match).not.toHaveBeenCalled()
    worker.fetch.mockRejectedValue(new TypeError('offline'))
    await expect(worker.ask('/account', { mode: 'navigate' })).resolves.toBe('stored /offline.html')
    await expect(worker.ask('/offline.js', { mode: 'no-cors' })).resolves.toBe('stored /offline.js')
  })

  it('switched off, removes its cache and itself and answers nothing', async () => {
    const off = source.replace('const ENABLED = true', 'const ENABLED = false')
    expect(off).not.toBe(source)
    const worker = start(off, ['openphotos-offline-old'])
    await worker.run('install')
    await worker.run('activate')
    expect(worker.stored).toEqual([])
    expect(worker.cacheNames).toEqual([])
    expect(worker.self.registration.unregister).toHaveBeenCalled()
    expect(worker.self.clients.claim).not.toHaveBeenCalled()
    expect(worker.ask('/', { mode: 'navigate' })).toBeUndefined()
  })

  it('has a new cache name whenever the offline page changes', () => {
    const hash = createHash('sha256')
    for (const file of ['offline.html', 'offline.js', 'theme.js', 'favicon.svg']) hash.update(read(file).toString().replaceAll('\r\n', '\n'))
    // A different value: write it into VERSION in public/sw.js, so browsers fetch the files again.
    expect(source.match(/const VERSION = '(.*)'/)?.[1]).toBe(hash.digest('hex').slice(0, 8))
  })
})

describe('the manifest', () => {
  const manifest = JSON.parse(read('manifest.webmanifest').toString())

  it('names icons that exist at the size it says, one of them maskable', () => {
    for (const icon of [...manifest.icons, { src: '/icons/apple-touch-icon.png', sizes: '180x180' }]) {
      const png = read(icon.src.slice(1))
      expect(`${png.readUInt32BE(16)}x${png.readUInt32BE(20)}`, icon.src).toBe(icon.sizes)
    }
    expect(manifest.icons.map((icon: { purpose: string }) => icon.purpose)).toContain('maskable')
  })

  it('opens as an app, in the colour of the page', () => {
    expect(manifest.display).toBe('standalone')
    const page = readFileSync(resolve(process.cwd(), 'index.html'), 'utf8')
    expect(page).toContain(`<meta name="theme-color" content="${manifest.theme_color}" />`)
  })
})
