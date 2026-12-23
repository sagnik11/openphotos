import { expect as baseExpect, test } from '@playwright/test'
import { expectNoSeriousViolations } from './a11y'
import { idOf, indexOf, library, loaded, makeRow, mockLibrary, tiles } from './libraryMock'

// The server library (OP-030) against a mocked server: pages, thumbnails in viewport order, the viewer, favorites,
// albums, live updates over SSE and the migration of a 0.1.0 library. The real stack is covered by the server's
// tests and the CI integration job; the contract is server/README.md, "Library API" and "Live updates".

// Generous waits: three browsers share the machine in CI, and a thousand tiles are a lot for a busy one.
const expect = baseExpect.configure({ timeout: 15_000 })
test.describe.configure({ timeout: 90_000 })

test('the timeline has the whole index at once, rows and thumbnails only near the viewport', async ({ page }) => {
  test.setTimeout(150_000)
  const m = await mockLibrary(page, library(1000))
  await page.goto('/')
  // One index request for the whole list (OP-034); no pages.
  await expect.poll(() => loaded(page)).toBe(1000)
  await expect(page.getByRole('heading', { name: 'Photos', level: 1 })).toBeVisible()
  await expect(page.getByText('1,000 photos', { exact: true })).toBeVisible()
  expect(m.requests.filter((r) => r.path === '/api/assets')).toEqual([])
  // Rows (names, thumbnails' versions, placeholders): the first ones together with the index, then only for the tiles
  // near the viewport, in a few requests; no request per row.
  expect(m.requests.filter((r) => r.path === '/api/assets/query')).toHaveLength(1)
  const first = page.locator('.photo-thumb').first()
  await expect(first).toHaveAttribute('style', /background-image: url\("data:image\/png;base64,/)
  expect(m.requests.filter((r) => /^\/api\/assets\/[^/]+$/.test(r.path) && !/\/(rows|query)$/.test(r.path))).toEqual([])

  // First paint: about one screen plus a screen of margin, in order from the top.
  await expect.poll(() => m.thumbs.length).toBeGreaterThan(5)
  await page.waitForTimeout(800)
  const firstPaint = [...m.thumbs]
  const viewport = page.viewportSize()!.height
  // The tiles within two screens of the top (the thumbnail queue's margin is a screen).
  const expected = await page.evaluate(
    (bottom) => [...document.querySelectorAll('[role="gridcell"][data-index]')].filter((el) => el.getBoundingClientRect().top < bottom).length,
    2 * viewport,
  )
  const firstRows = m.rowRequests.flat()
  expect(firstRows.length).toBeLessThanOrEqual(2 * expected)
  expect(Math.max(...firstRows.map((id) => indexOf(id, 1000)))).toBeLessThan(2 * expected)
  expect(firstPaint.length).toBeLessThanOrEqual(expected)
  expect(Math.max(...firstPaint.map((id) => indexOf(id, 1000)))).toBeLessThan(expected)
  expect(firstPaint[0]).toBe(idOf(1000))
  // Versioned, immutable URLs; nothing else appended.
  // Sized thumbnails where the server has them (thumb_s at 1x, thumb_m at 2x), `thumb` where it does not yet.
  const firstImg = page.locator('.photo-thumb img').first()
  await expect(firstImg).toHaveAttribute('src', `/api/assets/${idOf(1000)}/thumb_s?v=s1000`)
  await expect(firstImg).toHaveAttribute('srcset', `/api/assets/${idOf(1000)}/thumb_s?v=s1000 1x, /api/assets/${idOf(1000)}/thumb_m?v=m1000 2x`)
  const secondImg = page.locator('.photo-thumb img').nth(1)
  await expect(secondImg).toHaveAttribute('src', `/api/assets/${idOf(999)}/thumb?v=t999`)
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
  // every 16 ms (input arrives on its own clock, not the page's frames), until the end is reached. The tiles flown
  // past are never requested: neither their rows nor their thumbnails.
  await page.evaluate(
    () =>
      new Promise<void>((resolve) => {
        const started = performance.now()
        const timer = setInterval(() => {
          const atEnd = innerHeight + scrollY >= document.body.scrollHeight - 4
          if (atEnd || performance.now() - started > 60_000) {
            clearInterval(timer)
            return resolve()
          }
          window.dispatchEvent(new WheelEvent('wheel', { deltaY: 1500 }))
          window.scrollBy(0, 1500)
        }, 16)
      }),
  )
  await page.waitForTimeout(1000)
  // Windowed: only the rows near the viewport are in the DOM, not all 1,000 tiles.
  expect(await tiles(page).count()).toBeLessThanOrEqual(expected * 3)
  const indices = m.thumbs.map((id) => indexOf(id, 1000))
  const middle = indices.filter((i) => i >= 150 && i < 850)
  expect(middle).toEqual([])
  expect(m.rowRequests.flat().filter((id) => indexOf(id, 1000) >= 150 && indexOf(id, 1000) < 850)).toEqual([])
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
  await expect(viewer.locator('img').first()).toHaveAttribute('src', `/api/assets/${idOf(5)}/preview?v=p5`)
  await expect(viewer.getByRole('link', { name: 'Download original' })).toHaveAttribute('href', `/api/assets/${idOf(5)}/original?download=1`)
  await expectNoSeriousViolations(page)
  await viewer.getByRole('button', { name: 'Close photo' }).click()

  await page.getByRole('button', { name: 'Add to favorites' }).first().click()
  await expect(page.getByRole('button', { name: 'Remove from favorites' }).first()).toBeVisible()
  const put = m.requests.find((r) => r.method === 'PUT' && r.path === `/api/assets/${idOf(5)}/favorite`)!
  expect(put.headers['if-match']).toBe('"1"')
  expect(put.headers['x-openphotos-csrf']).toBe('1')
  await page.getByRole('navigation', { name: 'Library' }).getByRole('link', { name: /Favorites/ }).click()
  await expect(tiles(page)).toHaveCount(1)

  await page.getByRole('navigation', { name: 'Library' }).getByRole('link', { name: /Photos/ }).click()
  await page.getByRole('checkbox', { name: 'Select IMG_0003' }).click()
  await page.getByRole('button', { name: 'Add to album' }).click()
  const picker = page.getByRole('dialog', { name: 'Add 1 photo to an album' })
  await picker.getByLabel('New album name').fill('Lisbon')
  await expectNoSeriousViolations(page)
  await picker.getByRole('button', { name: 'Create album' }).click()
  await expect(page.getByRole('status').filter({ hasText: 'Added 1 photo to Lisbon' })).toBeVisible()
  expect(m.requests.find((r) => r.method === 'POST' && r.path === '/api/albums')!.body).toEqual({ name: 'Lisbon', assetIds: [idOf(3)] })
  await page.getByRole('navigation', { name: 'Library' }).getByRole('link', { name: /Albums/ }).click()
  await page.getByRole('main').getByRole('link', { name: /Lisbon/ }).click()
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
