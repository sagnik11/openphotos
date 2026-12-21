import { readFileSync } from 'node:fs'
import { expect as baseExpect, test, type Page, type Route } from '@playwright/test'
import { expectNoSeriousViolations } from './a11y'

// The server library (OP-030) against a mocked server: pages, thumbnails in viewport order, the viewer, favorites,
// albums, live updates over SSE and the migration of a 0.1.0 library. The real stack is covered by the server's
// tests and the CI integration job; the contract is server/README.md, "Library API" and "Live updates".

// Generous waits: three browsers share the machine in CI, and a thousand tiles are a lot for a busy one.
const expect = baseExpect.configure({ timeout: 15_000 })
test.describe.configure({ timeout: 90_000 })

const PNG = readFileSync(new URL('./fixtures/sunset.png', import.meta.url))
const THUMBHASH = 'IosCBYBoZluJiIiEd5iIgFiMoLUH'

type Row = Record<string, unknown> & { id: string; sortKey: string; favorite: boolean; rev: number; fileName: string }

/** Row `n` of the library; higher n is newer. Ids sort with n. */
function makeRow(n: number, over: Partial<Row> = {}): Row {
  const id = `a${String(n).padStart(5, '0')}`
  const minute = String(n % 60).padStart(2, '0')
  return {
    id,
    kind: 'photo',
    mime: 'image/jpeg',
    fileName: `IMG_${String(n).padStart(4, '0')}.jpg`,
    isRaw: false,
    pair: null,
    takenAt: { local: `2024-03-01T10:${minute}:00`, tzOffsetMin: 60, source: 'exif' },
    sortKey: `2024-03-01T10:00:00.${String(n).padStart(6, '0')}`,
    uploadedAt: '2024-04-01T00:00:00Z',
    width: 400,
    height: 300,
    durationMs: null,
    thumbhash: THUMBHASH,
    color: '#c08850',
    favorite: false,
    rev: 1,
    previewStatus: 'ready',
    previewError: null,
    videoStatus: null,
    // Even rows have the sized thumbnails; odd ones are not backfilled yet and list only `thumb`.
    variants: n % 2 ? { original: `o${n}`, thumb: `t${n}`, preview: `p${n}` } : { original: `o${n}`, thumb: `t${n}`, thumb_s: `s${n}`, thumb_m: `m${n}`, preview: `p${n}` },
    ...over,
  }
}

type Album = { id: string; name: string; members: Set<string> }

type Mock = {
  rows: Row[]
  albums: Album[]
  seq: number
  changed: Map<string, number>
  thumbs: string[]
  thumbVariants: string[]
  requests: Array<{ method: string; path: string; body: unknown; headers: Record<string, string> }>
}

const json = (route: Route, status: number, body: unknown) =>
  route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) }).catch(() => {})

const order = (a: Row, b: Row) => (a.sortKey < b.sortKey ? 1 : a.sortKey > b.sortKey ? -1 : a.id < b.id ? 1 : -1)

function albumOut(m: Mock, a: Album) {
  const cover = [...m.rows].sort(order).find((r) => a.members.has(r.id))
  const now = '2024-05-01T00:00:00Z'
  return {
    id: a.id,
    name: a.name,
    count: m.rows.filter((r) => a.members.has(r.id)).length,
    cover: cover ? { assetId: cover.id, thumb: (cover.variants as Record<string, string>).thumb } : null,
    coverAssetId: null,
    createdAt: now,
    updatedAt: now,
  }
}

async function mockLibrary(page: Page, rows: Row[]): Promise<Mock> {
  const m: Mock = { rows: [...rows], albums: [], seq: 1, changed: new Map(), thumbs: [], thumbVariants: [], requests: [] }
  const touch = (id: string) => m.changed.set(id, ++m.seq)
  await page.route('**/api/**', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const path = url.pathname
    const method = request.method()
    let body: unknown = null
    try {
      body = request.postDataJSON()
    } catch {
      body = null
    }
    m.requests.push({ method, path, body, headers: request.headers() })

    if (path === '/api/health') return json(route, 200, { status: 'ok', version: 'test' })
    if (path === '/api/auth/setup/status') return json(route, 200, { needsSetup: false, setupTokenRequired: true })
    if (path === '/api/auth/get-session') {
      return json(route, 200, {
        session: { id: 's1', token: 't', userId: 'u1', createdAt: new Date().toISOString() },
        user: { id: 'u1', email: 'm@example.com', name: 'Max', role: 'member' },
      })
    }
    if (path === '/api/me') {
      return json(route, 200, { id: 'u1', email: 'm@example.com', displayName: 'Max', role: 'member', libraryId: 'l1', createdAt: '2026-01-01T00:00:00Z' })
    }
    if (path === '/api/uploads' && method === 'GET') return json(route, 200, [])
    if (path === '/api/uploads/check') return json(route, 200, { known: {} })
    if (path === '/api/uploads' && method === 'POST') {
      // Every file is already on the server (the SHA-256 dedupe): the upload finishes at once with its asset.
      const b = body as { fileName: string }
      const n = 90_000 + m.rows.length
      const r = makeRow(n, { fileName: b.fileName })
      m.rows.push(r)
      touch(r.id)
      return json(route, 200, { duplicate: true, assetId: r.id, upload: null })
    }

    // Live updates: each connection gets the latest change and closes; EventSource reconnects after `retry`.
    if (path === '/api/events') {
      return route
        .fulfill({
          status: 200,
          headers: { 'content-type': 'text/event-stream', 'cache-control': 'no-cache' },
          body: `retry: 300\n\nid: ${m.seq}\nevent: change\ndata: {"seq":${m.seq}}\n\n`,
        })
        .catch(() => {})
    }
    if (path === '/api/library') {
      return json(route, 200, { assets: m.rows.length, favorites: m.rows.filter((r) => r.favorite).length, albums: m.albums.length, syncToken: String(m.seq) })
    }
    if (path === '/api/assets' || path === '/api/assets/query') {
      const q = path === '/api/assets/query' ? (body as Record<string, unknown>) : Object.fromEntries(url.searchParams)
      const album = (q.album ?? q.albumId) as string | undefined
      const members = album ? m.albums.find((a) => a.id === album)?.members : undefined
      const all = m.rows
        .filter((r) => !(q.favorite === true || q.favorite === 'true') || r.favorite)
        .filter((r) => !members || members.has(r.id))
        .sort(order)
      const limit = Number(q.limit ?? 100)
      const start = q.cursor ? all.findIndex((r) => r.id === q.cursor) + 1 : 0
      const items = all.slice(start, start + limit)
      return json(route, 200, { items, nextCursor: start + limit < all.length ? items.at(-1)!.id : null, syncToken: String(m.seq) })
    }
    if (path === '/api/changes') {
      const since = Number(url.searchParams.get('since'))
      const ids = [...m.changed].filter(([, s]) => s > since).map(([id]) => id)
      return json(route, 200, {
        assets: m.rows.filter((r) => ids.includes(r.id)),
        removedAssets: ids.filter((id) => !m.rows.some((r) => r.id === id)),
        albums: [],
        removedAlbums: [],
        next: String(m.seq),
        more: false,
      })
    }
    const media = /^\/api\/assets\/([^/]+)\/(thumb|thumb_s|thumb_m|preview|original)$/.exec(path)
    if (media) {
      if (media[2]!.startsWith('thumb')) {
        m.thumbs.push(media[1]!)
        m.thumbVariants.push(media[2]!)
      }
      return route
        .fulfill({ status: 200, contentType: 'image/png', headers: { 'cache-control': 'private, max-age=31536000, immutable' }, body: PNG })
        .catch(() => {})
    }
    const fav = /^\/api\/assets\/([^/]+)\/favorite$/.exec(path)
    if (fav) {
      const r = m.rows.find((x) => x.id === fav[1])
      if (!r) return json(route, 404, { detail: { code: 'not_found', message: 'Not found.' } })
      r.favorite = method === 'PUT'
      r.rev += 1
      touch(r.id)
      return json(route, 200, r)
    }
    if (path === '/api/albums' && method === 'GET') return json(route, 200, m.albums.map((a) => albumOut(m, a)))
    if (path === '/api/albums' && method === 'POST') {
      const b = body as { name: string; assetIds?: string[] }
      const existing = m.albums.find((a) => a.name === b.name)
      const a = existing ?? { id: `al${m.albums.length + 1}`, name: b.name, members: new Set<string>() }
      for (const id of b.assetIds ?? []) a.members.add(id)
      if (!existing) m.albums.push(a)
      return json(route, 201, albumOut(m, a))
    }
    const add = /^\/api\/albums\/([^/]+)\/assets$/.exec(path)
    if (add) {
      const a = m.albums.find((x) => x.id === add[1])!
      for (const id of (body as { assetIds: string[] }).assetIds) a.members.add(id)
      return json(route, 200, { count: 1 })
    }
    return json(route, 404, { detail: { code: 'not_found', message: 'Not found.' } })
  })
  return m
}

const library = (n: number) => Array.from({ length: n }, (_, i) => makeRow(i + 1))
const tiles = (page: Page) => page.locator('.photo-card')
/** How many photos the grid holds (only the rows near the viewport are in the DOM). */
const loaded = (page: Page) => page.locator('.photo-grid').getAttribute('data-count').then(Number)
/** Index (0 = newest) of a row id in a library of n. */
const indexOf = (id: string, n: number) => n - Number(id.slice(1))

test('the grid pages, shows placeholders at once and loads thumbnails only near the viewport', async ({ page }) => {
  test.setTimeout(150_000)
  const m = await mockLibrary(page, library(1000))
  await page.goto('/')
  await expect.poll(() => loaded(page)).toBe(100)
  await expect(page.getByRole('heading', { name: 'Photos', level: 1 })).toBeVisible()
  await expect(page.getByText('1,000 photos', { exact: true })).toBeVisible()
  // Every tile has its placeholder from the list response; no request per row.
  const first = page.locator('.photo-thumb').first()
  await expect(first).toHaveAttribute('style', /background-image: url\("data:image\/png;base64,/)
  expect(m.requests.filter((r) => /^\/api\/assets\/[^/]+$/.test(r.path))).toEqual([])

  // First paint: about one screen plus a screen of margin, in order from the top.
  await expect.poll(() => m.thumbs.length).toBeGreaterThan(5)
  await page.waitForTimeout(800)
  const firstPaint = [...m.thumbs]
  const columns = await page.evaluate(() => getComputedStyle(document.querySelector('.photo-grid')!).gridTemplateColumns.split(' ').length)
  const rowHeight = await first.evaluate((el) => el.closest('.photo-card')!.getBoundingClientRect().height)
  const viewport = page.viewportSize()!.height
  const expected = Math.ceil((2 * viewport) / rowHeight + 1) * columns
  expect(firstPaint.length).toBeLessThanOrEqual(expected)
  expect(Math.max(...firstPaint.map((id) => indexOf(id, 1000)))).toBeLessThan(expected)
  expect(firstPaint[0]).toBe('a01000')
  // Versioned, immutable URLs; nothing else appended.
  // Sized thumbnails where the server has them (thumb_s at 1x, thumb_m at 2x), `thumb` where it does not yet.
  const firstImg = page.locator('.photo-thumb img').first()
  await expect(firstImg).toHaveAttribute('src', '/api/assets/a01000/thumb_s?v=s1000')
  await expect(firstImg).toHaveAttribute('srcset', '/api/assets/a01000/thumb_s?v=s1000 1x, /api/assets/a01000/thumb_m?v=m1000 2x')
  const secondImg = page.locator('.photo-thumb img').nth(1)
  await expect(secondImg).toHaveAttribute('src', '/api/assets/a00999/thumb?v=t999')
  expect(await secondImg.getAttribute('srcset')).toBeNull()
  // The browser picks one size by the screen: thumb_s on 1x (Chromium, Firefox here), thumb_m on 2x (WebKit's
  // Desktop Safari profile); never both.
  const dpr = await page.evaluate(() => devicePixelRatio)
  expect(m.thumbVariants.filter((v) => v === (dpr >= 2 ? 'thumb_s' : 'thumb_m'))).toEqual([])
  expect(m.thumbVariants).toContain(dpr >= 2 ? 'thumb_m' : 'thumb_s')
  await expect(page.locator('.photo-thumb img').first()).toHaveAttribute('fetchpriority', 'high')
  await expect(page.locator('.photo-thumb img').first()).toHaveClass('is-loaded')
  await expectNoSeriousViolations(page)

  // Scrolling to the bottom quickly: a fling, as a wheel would make it: a wheel event and two screens of scroll
  // every 16 ms (input arrives on its own clock, not the page's frames), until every page is in and the end is
  // reached. Pages load as the end comes near; the tiles flown past are never requested.
  await page.evaluate(
    () =>
      new Promise<void>((resolve) => {
        const started = performance.now()
        const timer = setInterval(() => {
          const atEnd = innerHeight + scrollY >= document.body.scrollHeight - 4
          if ((atEnd && document.querySelector('.photo-grid')?.getAttribute('data-count') === '1000') || performance.now() - started > 60_000) {
            clearInterval(timer)
            return resolve()
          }
          window.dispatchEvent(new WheelEvent('wheel', { deltaY: 1500 }))
          window.scrollBy(0, 1500)
        }, 16)
      }),
  )
  await expect.poll(() => loaded(page)).toBe(1000)
  await page.waitForTimeout(1000)
  // Windowed: only the rows near the viewport are in the DOM, not all 1,000 tiles.
  expect(await tiles(page).count()).toBeLessThanOrEqual(expected * 3)
  const indices = m.thumbs.map((id) => indexOf(id, 1000))
  const middle = indices.filter((i) => i >= 150 && i < 850)
  expect(middle).toEqual([])
  expect(m.thumbs.length).toBeLessThan(firstPaint.length + 4 * expected)
  // The tiles at the bottom did load, once the fling stopped.
  expect(indices.some((i) => i >= 990)).toBe(true)
  // Every thumbnail was asked for once (then it is in the browser cache).
  expect(new Set(m.thumbs).size).toBe(m.thumbs.length)
})

test('the viewer shows the preview, and a favorite and an album are saved', async ({ page }) => {
  const m = await mockLibrary(page, library(5))
  await page.goto('/')
  await expect(tiles(page)).toHaveCount(5)

  await page.getByRole('button', { name: 'Open IMG_0005' }).click()
  const viewer = page.getByRole('dialog', { name: 'IMG_0005' })
  await expect(viewer.locator('img').first()).toHaveAttribute('src', '/api/assets/a00005/preview?v=p5')
  await expect(viewer.getByRole('link', { name: 'Download original' })).toHaveAttribute('href', '/api/assets/a00005/original?download=1')
  await expectNoSeriousViolations(page)
  await viewer.getByRole('button', { name: 'Close photo' }).click()

  await page.getByRole('button', { name: 'Add to favorites' }).first().click()
  await expect(page.getByRole('button', { name: 'Remove from favorites' }).first()).toBeVisible()
  const put = m.requests.find((r) => r.method === 'PUT' && r.path === '/api/assets/a00005/favorite')!
  expect(put.headers['if-match']).toBe('"1"')
  expect(put.headers['x-openphotos-csrf']).toBe('1')
  await page.getByRole('navigation', { name: 'Library' }).getByRole('link', { name: /Favorites/ }).click()
  await expect(tiles(page)).toHaveCount(1)

  await page.getByRole('navigation', { name: 'Library' }).getByRole('link', { name: /Photos/ }).click()
  await page.getByRole('button', { name: 'Select IMG_0003' }).click()
  await page.getByRole('button', { name: 'Add to album' }).click()
  const picker = page.getByRole('dialog', { name: 'Add 1 photo to an album' })
  await picker.getByLabel('New album name').fill('Lisbon')
  await expectNoSeriousViolations(page)
  await picker.getByRole('button', { name: 'Create album' }).click()
  await expect(page.getByRole('status').filter({ hasText: 'Added 1 photo to Lisbon' })).toBeVisible()
  expect(m.requests.find((r) => r.method === 'POST' && r.path === '/api/albums')!.body).toEqual({ name: 'Lisbon', assetIds: ['a00003'] })
  await page.getByRole('navigation', { name: 'Library' }).getByRole('link', { name: /Albums/ }).click()
  await page.getByRole('link', { name: /Lisbon/ }).click()
  await expect(page.getByRole('heading', { name: 'Lisbon', level: 1 })).toBeVisible()
  await expect(tiles(page)).toHaveCount(1)
})

test('a new upload appears live, and a pending photo says it is processing', async ({ page }) => {
  const m = await mockLibrary(page, library(2))
  await page.goto('/')
  await expect(tiles(page)).toHaveCount(2)
  // Another device uploads: the server's change log gets a row and the live stream says so.
  const fresh = makeRow(5000, { fileName: 'Fresh.jpg', previewStatus: 'pending', variants: { original: 'o' } })
  m.rows.push(fresh)
  m.changed.set(fresh.id, ++m.seq)
  await expect(page.getByRole('button', { name: 'Open Fresh' })).toBeVisible()
  await expect(tiles(page).first()).toContainText('Processing…')
  await expect(tiles(page)).toHaveCount(3)
})

test('offers to upload a 0.1.0 library, keeping favorites and albums, then clears it', async ({ page }) => {
  const m = await mockLibrary(page, [])
  const jpeg = `data:image/jpeg;base64,${Buffer.from('jpeg-bytes').toString('base64')}`
  await page.addInitScript((url) => {
    if (sessionStorage.getItem('seeded')) return
    sessionStorage.setItem('seeded', '1')
    localStorage.setItem(
      'openphotos.library',
      JSON.stringify([
        { id: '1', name: 'Harbor', url, createdAt: Date.UTC(2023, 4, 1), favorite: true, album: 'Lisbon' },
        { id: '2', name: 'Tram', url: url.replace('jpeg-', 'tram-'), createdAt: Date.UTC(2023, 4, 2), favorite: false, album: 'Lisbon' },
      ]),
    )
  }, jpeg)
  await page.goto('/')
  const offer = page.getByRole('region', { name: 'Photos saved in this browser' })
  await expect(offer).toContainText('This browser holds 2 photos from before you used a server.')
  await expectNoSeriousViolations(page)
  await offer.getByRole('button', { name: 'Upload to my library' }).click()
  await expect(offer).toContainText('All 2 photos are in your library.')
  const uploads = m.requests.filter((r) => r.method === 'POST' && r.path === '/api/uploads').map((r) => r.body as Record<string, unknown>)
  expect(uploads.map((u) => u.fileName).sort()).toEqual(['Harbor.jpg', 'Tram.jpg'])
  expect(uploads.find((u) => u.fileName === 'Harbor.jpg')!.lastModified).toBe(Date.UTC(2023, 4, 1))
  expect(m.requests.filter((r) => r.method === 'PUT' && r.path.endsWith('/favorite'))).toHaveLength(1)
  expect(m.albums.map((a) => [a.name, a.members.size])).toEqual([['Lisbon', 2]])
  await expect(tiles(page)).toHaveCount(2)

  await offer.getByRole('button', { name: 'Remove from this browser' }).click()
  await expect(offer).toBeHidden()
  expect(await page.evaluate(() => localStorage.getItem('openphotos.library'))).toBeNull()
})
