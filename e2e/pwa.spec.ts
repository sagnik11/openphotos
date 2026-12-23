import { readdirSync, readFileSync } from 'node:fs'
import { createServer, type Server } from 'node:http'
import type { AddressInfo } from 'node:net'
import { extname, resolve } from 'node:path'
import { expect, test as base, type Page } from '@playwright/test'
import { expectNoSeriousViolations } from './a11y'
import { mockServer, newWorld } from './authMock'

// Installing and the service worker (public/sw.js). The worker's requests do not pass through page.route, so these
// tests bring their own server for the built app: a deploy is a change of its files, offline is the server gone.

const dist = resolve(process.cwd(), 'dist')
const csp = readFileSync(resolve(process.cwd(), 'deploy/Caddyfile'), 'utf8').match(/Content-Security-Policy "([^"]+)"/)![1]
const types: Record<string, string> = {
  '.html': 'text/html',
  '.js': 'application/javascript',
  '.css': 'text/css',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.woff2': 'font/woff2',
  '.webmanifest': 'application/manifest+json',
}

type Seen = { method: string; path: string; range?: string; bytes: number }

class Site {
  /** Files of the current "deploy" that differ from dist/; null: the file is gone. */
  files = new Map<string, string | null>()
  seen: Seen[] = []
  private server: Server | null = null
  private port = 0

  get url() {
    return `http://127.0.0.1:${this.port}`
  }

  private read(path: string) {
    const changed = this.files.get(path)
    if (changed !== undefined) return changed
    try {
      return readFileSync(resolve(dist, `.${path}`))
    } catch {
      return null
    }
  }

  async up() {
    this.server = createServer((req, res) => {
      const path = new URL(req.url!, this.url).pathname
      let bytes = 0
      req.on('data', (chunk: Buffer) => (bytes += chunk.length))
      req.on('end', () => {
        if (path.startsWith('/api/')) {
          this.seen.push({ method: req.method!, path, range: req.headers.range, bytes })
          if (path === '/api/health') return void res.writeHead(404).end()
          if (path === '/api/events') {
            res.writeHead(200, { 'content-type': 'text/event-stream' })
            return void res.write('data: live\n\n')
          }
          if (path === '/api/video') return void res.writeHead(206, { 'content-range': 'bytes 0-3/10' }).end('0123')
          if (path === '/api/zip') {
            return void res.writeHead(200, { 'content-type': 'application/zip', 'content-disposition': 'attachment; filename="photos.zip"' }).end('zip')
          }
          return void res.writeHead(200, { 'content-type': 'application/json' }).end('{"secret":"holiday.jpg"}')
        }
        let body = path === '/' ? null : this.read(path)
        const asset = path.startsWith('/assets/')
        if (body === null && asset) return void res.writeHead(404).end()
        const type = body === null ? 'text/html' : (types[extname(path)] ?? 'application/octet-stream')
        body ??= this.read('/index.html')!
        res.writeHead(200, {
          'content-type': type,
          'cache-control': asset ? 'public, max-age=31536000, immutable' : 'no-cache',
          'content-security-policy': csp,
          'x-content-type-options': 'nosniff',
        })
        res.end(req.method === 'HEAD' ? undefined : body)
      })
    })
    await new Promise<void>((done) => this.server!.listen(this.port, '127.0.0.1', done))
    this.port = (this.server.address() as AddressInfo).port
  }

  async down() {
    const server = this.server
    if (!server) return
    this.server = null
    server.closeAllConnections()
    await new Promise((done) => server.close(done))
  }
}

const test = base.extend<{ site: Site }>({
  site: async ({ browserName }, provide) => {
    void browserName
    const site = new Site()
    await site.up()
    await provide(site)
    await site.down()
  },
})

const controlled = (page: Page) => page.waitForFunction(() => !!navigator.serviceWorker.controller)

/** Every address in every cache of the page's origin. */
const cached = (page: Page) =>
  page.evaluate(async () => {
    const found: string[] = []
    for (const name of await caches.keys()) {
      for (const request of await (await caches.open(name)).keys()) found.push(new URL(request.url).pathname)
    }
    return found.sort()
  })

const OFFLINE_FILES = ['/favicon.svg', '/offline.html', '/offline.js', '/theme.js']
const appHeading = (page: Page) => page.getByRole('heading', { name: 'Your library is quiet' })

test.describe('the worker', () => {
  test.use({ serviceWorkers: 'allow' })

  test('without a connection the app says so, and comes back by itself', async ({ page, site }) => {
    await page.goto(site.url)
    await controlled(page)
    await expect.poll(() => cached(page)).toEqual(OFFLINE_FILES)

    await site.down()
    await page.goto(`${site.url}/albums`)
    await expect(page.getByRole('heading', { name: "You're offline" })).toBeVisible()
    await expect(page.getByRole('link', { name: 'Try again' })).toBeVisible()
    // The offline page has its theme with no server either.
    await page.emulateMedia({ colorScheme: 'dark' })
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
    await expectNoSeriousViolations(page)

    await site.up()
    // Nothing is clicked: offline.js asks again every few seconds.
    await expect(page.getByRole('heading', { name: "You're offline" })).toHaveCount(0, { timeout: 20_000 })
    await expect(page).toHaveURL(`${site.url}/albums`)
    await expect(page.locator('.app-shell')).toBeVisible()
  })

  test('stays out of the way of the server: bodies, ranges, live events and downloads', async ({ page, site }) => {
    await page.goto(site.url)
    await controlled(page)
    const fromWorker: string[] = []
    page.on('response', (response) => {
      if (response.url().includes('/api/') && response.fromServiceWorker()) fromWorker.push(response.url())
    })

    const got = await page.evaluate(async () => {
      const part = new Uint8Array(8 * 1024 * 1024)
      const upload = await new Promise<number>((done) => {
        const xhr = new XMLHttpRequest()
        xhr.open('PUT', '/api/uploads/u1/parts/1')
        xhr.onloadend = () => done(xhr.status)
        xhr.send(part)
      })
      const signIn = await fetch('/api/auth/sign-in/email', { method: 'POST', body: '{}' })
      const video = await fetch('/api/video', { headers: { Range: 'bytes=0-3' } })
      const event = await new Promise<string>((done) => {
        const source = new EventSource('/api/events')
        source.onmessage = (message) => {
          source.close()
          done(message.data as string)
        }
      })
      await fetch('/api/library')
      return { upload, signIn: signIn.status, video: video.status, event }
    })
    expect(got).toEqual({ upload: 200, signIn: 200, video: 206, event: 'live' })

    const download = page.waitForEvent('download')
    await page.evaluate(() => {
      const link = document.createElement('a')
      link.href = '/api/zip'
      link.download = ''
      document.body.append(link)
      link.click()
    })
    expect((await download).suggestedFilename()).toBe('photos.zip')

    expect(site.seen).toContainEqual(expect.objectContaining({ path: '/api/uploads/u1/parts/1', method: 'PUT', bytes: 8 * 1024 * 1024 }))
    expect(site.seen).toContainEqual(expect.objectContaining({ path: '/api/video', range: 'bytes=0-3' }))
    expect(fromWorker).toEqual([])
    // Nothing the server answered is kept, so there is nothing to read after signing out.
    expect(await cached(page)).toEqual(OFFLINE_FILES)
  })

  test('a deploy: the open tab whose code is gone offers to reload, and then runs the new version', async ({ page, site }) => {
    await page.goto(site.url)
    await controlled(page)
    await expect(appHeading(page)).toBeVisible()

    // The next version: its entry and the Places page have new names, the old files are gone, the worker is new.
    const names = readdirSync(resolve(dist, 'assets'))
    const text = (path: string) => readFileSync(resolve(dist, `.${path}`), 'utf8')
    const entry = text('/index.html').match(/src="\/assets\/(index-[^"]+\.js)"/)![1]
    const places = names.find((name) => /^PlacesPage-.*\.js$/.test(name))!
    const next = (name: string) => name.replace(/\.js$/, '-v2.js')
    const renamed = (path: string) => text(path).replaceAll(entry, next(entry)).replaceAll(places, next(places))
    site.files.set('/index.html', renamed('/index.html').replace('<head>', '<head><meta name="version" content="2" />'))
    site.files.set(`/assets/${next(entry)}`, renamed(`/assets/${entry}`))
    site.files.set(`/assets/${next(places)}`, renamed(`/assets/${places}`))
    site.files.set(`/assets/${entry}`, null)
    site.files.set(`/assets/${places}`, null)
    site.files.set('/sw.js', text('/sw.js').replace(/const VERSION = '.*'/, "const VERSION = 'next'"))

    // The open tab, still on the old version, asks for a page whose file is gone.
    await page.evaluate(() => {
      history.pushState({}, '', '/places')
      dispatchEvent(new PopStateEvent('popstate'))
    })
    await expect(page.getByRole('heading', { name: 'This page did not load' })).toBeVisible()
    await page.getByRole('button', { name: 'Reload' }).click()
    await expect(page.locator('meta[name=version]')).toHaveAttribute('content', '2')
    await expect(page.getByRole('heading', { name: 'This page did not load' })).toHaveCount(0)
    await expect(page.locator('.app-shell')).toBeVisible()
    // The new worker took over and dropped the old cache.
    await expect.poll(() => page.evaluate(() => caches.keys())).toEqual(['openphotos-offline-next'])
    expect(await cached(page)).toEqual(OFFLINE_FILES)
  })

  test('switched off with a deploy, it removes itself', async ({ page, site }) => {
    await page.goto(site.url)
    await controlled(page)
    await expect.poll(() => cached(page)).toEqual(OFFLINE_FILES)

    site.files.set('/sw.js', readFileSync(resolve(dist, 'sw.js'), 'utf8').replace('const ENABLED = true', 'const ENABLED = false'))
    await page.reload()
    await expect.poll(() => page.evaluate(() => caches.keys())).toEqual([])
    // The page registers it again on every visit; switched off, it unregisters itself each time.
    await expect.poll(() => page.evaluate(async () => (await navigator.serviceWorker.getRegistrations()).length)).toBe(0)
    await site.down()
    await expect(page.reload()).rejects.toThrow()
  })
})

test.describe('installing', () => {
  const open = async (page: Page) => {
    await mockServer(page, newWorld({ sessionUserId: 'u-owner' }))
    await page.goto('/account')
    return page.getByRole('region', { name: 'Install the app' })
  }

  test('the app is installable: a manifest and icons the browser can fetch', async ({ page, request }) => {
    await page.goto('/')
    const href = await page.locator('link[rel=manifest]').getAttribute('href')
    const manifest = await (await request.get(href!)).json()
    expect(manifest.display).toBe('standalone')
    for (const icon of [...manifest.icons.map((i: { src: string }) => i.src), '/icons/apple-touch-icon.png']) {
      expect((await request.get(icon)).headers()['content-type'], icon).toBe('image/png')
    }
  })

  test('Settings: a button when the browser offers installing, and no pop-up of its own', async ({ page }) => {
    const panel = await open(page)
    await expect(panel).toBeVisible()
    await page.evaluate(() => {
      const offer = Object.assign(new Event('beforeinstallprompt', { cancelable: true }), {
        prompt: async () => void (document.body.dataset.prompted = 'yes'),
        userChoice: Promise.resolve({ outcome: 'accepted' }),
      })
      dispatchEvent(offer)
      document.body.dataset.prevented = String(offer.defaultPrevented)
    })
    await expect(page.locator('body')).toHaveAttribute('data-prevented', 'true')
    await expect(page.locator('body')).not.toHaveAttribute('data-prompted', 'yes')
    await panel.getByRole('button', { name: 'Install OpenPhotos' }).click()
    await expect(page.locator('body')).toHaveAttribute('data-prompted', 'yes')
    await expectNoSeriousViolations(page)
  })

  test.describe('on an iPhone', () => {
    test.use({
      userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1',
      viewport: { width: 390, height: 844 },
    })

    test("Settings: Safari's steps", async ({ page }) => {
      const panel = await open(page)
      await expect(panel.getByText('Choose Add to Home Screen.')).toBeVisible()
      await expect(panel.getByRole('button')).toHaveCount(0)
    })
  })
})

test('a lost connection is said in the open app, and unsaid when it is back', async ({ page, context }) => {
  await page.goto('/')
  await expect(appHeading(page)).toBeVisible()
  await context.setOffline(true)
  await expect(page.getByText("You're offline.")).toBeVisible()
  await context.setOffline(false)
  await expect(page.getByText("You're offline.")).toHaveCount(0)
})
