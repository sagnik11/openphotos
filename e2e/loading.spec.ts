import { expect, test, type Page, type Route } from '@playwright/test'
import { expectNoSeriousViolations } from './a11y'
import { mockServer, newWorld } from './authMock'
import { idOf, makeRow, mockLibrary, type Mock } from './libraryMock'

// What is loading, what is there and what failed (and that they never look alike): the mocks hold back or refuse the
// requests behind each part of the app. Starting the app itself is start.spec.ts.

const json = (route: Route, body: unknown, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) })
const down = (route: Route) => route.fulfill({ status: 503, headers: { 'Retry-After': '1' }, body: '' })

/** Holds every request to `url` until `open` is called. */
async function hold(page: Page, url: string | RegExp) {
  let open = () => {}
  const gate = new Promise<void>((resolve) => (open = resolve))
  await page.route(url, async (route) => {
    await gate
    await route.fallback()
  })
  return open
}

/** Refuses requests to `url` while `state.down`. */
async function breakable(page: Page, url: string | RegExp) {
  const state = { down: true }
  await page.route(url, (route) => (state.down ? down(route) : route.fallback()))
  return state
}

/** No live updates: with them the app recovers by itself, and these tests are about its button. */
const noEvents = (page: Page) => page.route('**/api/events', () => new Promise<void>(() => {}))

const tile = (page: Page, n: number) => page.locator(`[role=gridcell][data-id="${idOf(n)}"]`)
const heading = (page: Page) => page.locator('.section-heading')

/** The rows of the tiles: the first ones, asked for with the index, and those asked for by id. */
const ROWS = /\/api\/assets\/(rows|query)$/

test.describe('the library', () => {
  test('a skeleton until the photos are in, and no count or empty library before that', async ({ page }) => {
    await mockLibrary(page, Array.from({ length: 12 }, (_, i) => makeRow(i + 1)))
    const openIndex = await hold(page, '**/api/timeline/index')
    const openMeta = await hold(page, '**/api/library')
    await page.goto('/')
    await expect(page.getByRole('status').getByText('Loading photos…')).toBeVisible()
    await expect(page.locator('.loading--timeline .skeleton').first()).toBeVisible()
    await expect(heading(page).getByText('Loading…')).toBeVisible()
    await expect(page.getByText(/\b0 photos|library is quiet/)).toHaveCount(0)
    await expectNoSeriousViolations(page)
    openIndex()
    openMeta()
    await expect(tile(page, 12)).toBeVisible()
    await expect(page.locator('.loading')).toHaveCount(0)
    await expect(heading(page).getByText('12 photos')).toBeVisible()
  })

  test('the first pictures wait for one round of answers, and what can wait comes after them', async ({ page }) => {
    const m = await mockLibrary(page, Array.from({ length: 12 }, (_, i) => makeRow(i + 1)))
    const asked = (path: string) => m.requests.filter((r) => r.path === path).length
    const openIndex = await hold(page, '**/api/timeline/index')
    const openThumbs = await hold(page, /\/api\/assets\/[^/]+\/thumb/)
    await page.goto('/')
    await expect.poll(() => asked('/api/assets/query')).toBe(1) // the rows do not wait for the index
    openIndex()
    await expect(tile(page, 12)).toHaveAttribute('aria-description', 'Loading')
    expect(asked('/api/assets/rows')).toBe(0)
    expect(asked('/api/facets')).toBe(0)
    expect(asked('/api/storage/usage')).toBe(0)
    openThumbs()
    await expect(page.locator('.timeline-tile img.is-loaded')).toHaveCount(12)
    await expect.poll(() => asked('/api/facets')).toBe(1)
    await expect.poll(() => asked('/api/storage/usage')).toBe(1)
  })

  test('an empty library says so only once the answer is in', async ({ page }) => {
    const m = await mockLibrary(page, [])
    const asked = (path: string) => m.requests.filter((r) => r.path === path).length
    const open = await hold(page, '**/api/timeline/index')
    await page.goto('/')
    await expect(page.getByText('Loading photos…')).toBeVisible()
    await expect(page.getByRole('heading', { name: 'Your library is quiet' })).toHaveCount(0)
    expect(asked('/api/storage/usage')).toBe(0)
    open()
    await expect(page.getByRole('heading', { name: 'Your library is quiet' })).toBeVisible()
    // No pictures to wait for: what comes after them starts now, not after the 4 seconds.
    await expect.poll(() => asked('/api/storage/usage'), { timeout: 1500 }).toBe(1)
    await expect.poll(() => asked('/api/facets'), { timeout: 1500 }).toBe(1)
    await expect(page.getByText('Loading photos…')).toHaveCount(0)
  })

  test('photos that could not be loaded: an error with Try again, not an empty library', async ({ page }) => {
    await mockLibrary(page, [makeRow(1)])
    const index = await breakable(page, '**/api/timeline/index')
    await page.goto('/')
    const alert = page.getByRole('alert').filter({ hasText: 'Your photos could not be loaded.' })
    await expect(alert).toBeVisible({ timeout: 15_000 })
    await expect(page.getByText(/\b0 photos|library is quiet/)).toHaveCount(0)
    await expectNoSeriousViolations(page)
    index.down = false
    await alert.getByRole('button', { name: 'Try again' }).click()
    await expect(tile(page, 1)).toBeVisible()
  })

  test('many photos processing: one line with the count, still tiles, and nothing on top of their words', async ({ page }) => {
    await page.setViewportSize({ width: 650, height: 900 })
    const pending = { previewStatus: 'pending' as const, variants: { original: 'o' } }
    const mock = await mockLibrary(page, Array.from({ length: 12 }, (_, i) => makeRow(i + 1, { ...pending, ...(i % 3 ? {} : { width: 900, height: 1600 }) })))
    await page.goto('/')
    const line = page.locator('.processing-line')
    await expect(line).toHaveText('Processing 12 photos on the server')
    await expect(page.locator('.timeline .spinner')).toHaveCount(0)
    await expectNoSeriousViolations(page)
    // With the pointer on a tile its controls come out, clear of the word.
    for (const n of [12, 10]) {
      await tile(page, n).hover()
      const clear = await tile(page, n).evaluate((el) => {
        const word = el.querySelector('.timeline-state > span')!.getBoundingClientRect()
        const controls = [...el.querySelectorAll('.select-btn, .favorite-btn')].map((b) => b.getBoundingClientRect())
        return controls.every((b) => b.bottom <= word.top || b.right <= word.left || b.left >= word.right)
      })
      expect(clear).toBe(true)
    }
    const finish = (from: number, to: number) => {
      for (let i = from; i < to; i++) {
        Object.assign(mock.rows[i]!, makeRow(i + 1))
        mock.changed.set(mock.rows[i]!.id, ++mock.seq)
      }
    }
    finish(0, 5)
    await expect(line).toHaveText('Processing on the server: 5 of 12 photos done', { timeout: 15_000 })
    await expect(line.getByRole('progressbar')).toHaveAttribute('value', '5')
    finish(5, 12)
    await expect(line).toHaveCount(0, { timeout: 15_000 })
  })

  test('tiles: loading, still processing and failed look different, and a failed one can be tried again', async ({ page }) => {
    const m = await mockLibrary(page, [makeRow(1), makeRow(2), makeRow(3, { previewStatus: 'pending', variants: { original: 'o3' } })])
    const broken = await breakable(page, new RegExp(`/api/assets/${idOf(2)}/thumb`))
    const open = await hold(page, new RegExp(`/api/assets/${idOf(1)}/thumb`))
    await page.goto('/')
    await expect(tile(page, 1)).toHaveAttribute('aria-description', 'Loading')
    await expect(tile(page, 1).locator('.photo-thumb')).toHaveClass(/is-loading/)
    await expect(tile(page, 3).getByText('Processing…')).toBeVisible()
    await expect(tile(page, 3)).not.toHaveAttribute('aria-description')
    // It asks again by itself first.
    await expect(tile(page, 2).getByText('Couldn’t load')).toBeVisible({ timeout: 15_000 })
    await expectNoSeriousViolations(page)

    open()
    await expect(tile(page, 1).locator('img.is-loaded')).toBeVisible()
    await expect(tile(page, 1)).not.toHaveAttribute('aria-description')
    broken.down = false
    await tile(page, 2).getByRole('button', { name: 'Try again' }).click()
    await expect(tile(page, 2).locator('img.is-loaded')).toBeVisible()
    expect(m.requests.length).toBeGreaterThan(0)
  })

  test('tiles whose details did not arrive offer to try again', async ({ page }) => {
    await mockLibrary(page, [makeRow(1), makeRow(2)])
    const rows = await breakable(page, ROWS)
    await page.goto('/')
    await expect(tile(page, 1).getByText('Couldn’t load')).toBeVisible()
    rows.down = false
    await tile(page, 1).getByRole('button', { name: 'Try again' }).click()
    await expect(page.locator('.timeline-tile img.is-loaded')).toHaveCount(2)
  })

  test('a filter keeps the old photos in view, and says it is updating, until the new ones are in', async ({ page }) => {
    await mockLibrary(page, [makeRow(1), makeRow(2, { kind: 'video', mime: 'video/mp4', videoStatus: 'ready' })])
    await page.goto('/')
    await expect(tile(page, 1)).toBeVisible()
    const open = await hold(page, '**/api/timeline/index')
    await page.getByRole('toolbar', { name: 'Filters' }).getByRole('button', { name: /^Type/ }).click()
    await page.getByRole('dialog').getByRole('checkbox', { name: /^Video/ }).check()
    await expect(page.getByText('Updating…')).toBeVisible()
    await expect(tile(page, 1)).toBeVisible()
    await expect(page.locator('.timeline')).toHaveCSS('opacity', '0.55')
    open()
    await expect(tile(page, 1)).toHaveCount(0)
    await expect(tile(page, 2)).toBeVisible()
    await expect(page.getByText('Updating…')).toHaveCount(0)
    await expect(page.locator('.timeline')).toHaveCSS('opacity', '1')
  })
})

test('albums: loading, failed and none are three different pages', async ({ page }) => {
  await mockLibrary(page, [makeRow(1)])
  await noEvents(page)
  const albums = await breakable(page, '**/api/albums')
  const open = await hold(page, '**/api/albums')
  await page.goto('/albums')
  await expect(page.getByText('Loading your albums…')).toBeVisible()
  await expect(page.getByText(/No albums yet|\b0 albums/)).toHaveCount(0)
  open()
  const alert = page.getByRole('alert').filter({ hasText: 'Your albums could not be loaded.' })
  await expect(alert).toBeVisible()
  await expect(page.getByText(/No albums yet|\b0 albums/)).toHaveCount(0)
  await expectNoSeriousViolations(page)
  albums.down = false
  await alert.getByRole('button', { name: 'Try again' }).click()
  await expect(page.getByRole('heading', { name: 'No albums yet' })).toBeVisible()
  await expectNoSeriousViolations(page)
})

test('a page whose code does not arrive says so and offers to reload', async ({ page }) => {
  await mockLibrary(page, [makeRow(1)])
  await page.route(/\/assets\/PlacesPage[^/]*\.js/, (route) => route.abort())
  await page.goto('/places')
  await expect(page.getByRole('heading', { name: 'This page did not load' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Reload' })).toBeVisible()
  await expectNoSeriousViolations(page)
})

test.describe('the viewer', () => {
  test('says that the photo is loading, then that it failed, and tries again', async ({ page }) => {
    await mockLibrary(page, [makeRow(1)])
    // By link, with nothing of the photo loaded before: Firefox and WebKit keep a thumbnail the grid has shown and
    // fall back to it without asking, which is a picture and not a failure.
    const media = new RegExp(`/api/assets/${idOf(1)}/(preview|thumb_m|thumb)\\b`)
    const state = await breakable(page, media)
    const open = await hold(page, media)
    await page.goto(`/?open=${idOf(1)}`)
    const viewer = page.getByRole('dialog')
    await expect(viewer.getByRole('status').getByText('Loading the photo…')).toBeVisible()
    open()
    const alert = viewer.getByRole('alert')
    await expect(alert).toContainText('This photo could not be loaded.')
    await expectNoSeriousViolations(page)
    state.down = false
    await alert.getByRole('button', { name: 'Try again' }).click()
    await expect(viewer.locator('.zoom-stage[data-ready]')).toBeVisible()
    await expect(viewer.getByText('Loading the photo…')).toHaveCount(0)
  })

  test('a link to a photo: loading, then failed with Try again; a photo that is gone says so', async ({ page }) => {
    await mockLibrary(page, [makeRow(1)])
    const rows = await breakable(page, ROWS)
    const open = await hold(page, ROWS)
    await page.goto(`/?open=${idOf(1)}`)
    const viewer = page.getByRole('dialog')
    await expect(viewer.getByText('Loading the photo…')).toBeVisible()
    open()
    await expect(viewer.getByRole('alert')).toContainText('This photo could not be loaded.')
    rows.down = false
    await viewer.getByRole('button', { name: 'Try again' }).click()
    await expect(viewer.getByRole('heading', { name: 'IMG_0001' })).toBeVisible()

    await page.goto(`/?open=${idOf(999)}`)
    await expect(viewer.getByRole('alert')).toHaveText('This photo is no longer here.')
    await expectNoSeriousViolations(page)
    await viewer.getByRole('button', { name: 'Close photo' }).click()
    await expect(viewer).toHaveCount(0)
  })
})

test.describe('buttons and forms', () => {
  test('testing a bucket says what is happening, once', async ({ page }) => {
    const world = await mockServer(page, newWorld({ sessionUserId: 'u-owner' }))
    const open = await hold(page, '**/api/admin/storage/test')
    await page.goto('/admin/storage')
    await page.getByLabel('Bucket name').fill('photos-bucket')
    await page.getByLabel('Access key ID').fill('key')
    await page.getByLabel('Secret access key').fill('secret')
    const button = page.locator('form button[type=submit]')
    await button.click()
    await expect(button).toHaveText('Testing the bucket…')
    await expect(button).toBeFocused()
    await expect(page.getByText('All results appear together when it is done.')).toBeVisible()
    await button.click({ force: true })
    await page.getByLabel('Bucket name').press('Enter')
    await expectNoSeriousViolations(page)
    open()
    await expect(button).toHaveText('Test connection')
    await expect(page.getByRole('button', { name: 'Save bucket' })).toBeEnabled()
    expect(world.requests.filter((r) => r.path === '/api/admin/storage/test')).toHaveLength(1)
  })

  test('deleting an album is asked for once', async ({ page }) => {
    const m = await mockLibrary(page, [makeRow(1)])
    m.albums.push({ id: 'al1', name: 'Goa', members: new Set([idOf(1)]) })
    let deletes = 0
    let open = () => {}
    const gate = new Promise<void>((resolve) => (open = resolve))
    await page.route('**/api/albums/al1', async (route) => {
      if (route.request().method() !== 'DELETE') return route.fallback()
      deletes++
      await gate
      await route.fallback()
    })
    await page.goto('/albums/al1')
    await page.getByRole('button', { name: 'Delete album' }).click()
    const confirm = page.getByRole('dialog').locator('.btn--danger')
    await confirm.click()
    await expect(confirm).toHaveText('Deleting…')
    await confirm.click({ force: true })
    open()
    await expect(page).toHaveURL(/\/albums$/)
    expect(deletes).toBe(1)
  })
})

/** An upload of one small file whose photo the server then still has to process. */
async function mockUpload(page: Page, m: Mock, row: ReturnType<typeof makeRow>) {
  const upload = {
    id: 'up-1', state: 'uploading', fileName: row.fileName, size: 1000, mime: 'image/jpeg', kind: 'photo', isRaw: false, partSize: 262_144, partCount: 1,
    receivedParts: [], receivedBytes: 0, createdAt: new Date().toISOString(), expiresAt: new Date(Date.now() + 86_400_000).toISOString(), assetId: null, duplicate: false, failure: null,
  }
  await page.route('**/api/uploads', (route) => (route.request().method() === 'POST' ? json(route, { duplicate: false, assetId: null, upload }, 201) : route.fallback()))
  await page.route('**/api/uploads/up-1/parts/1', (route) => json(route, { partNumber: 1, size: 1000, sha256: 'x', alreadyStored: false }))
  await page.route('**/api/uploads/up-1/complete', (route) => {
    m.rows.push(row)
    m.changed.set(row.id, ++m.seq)
    return json(route, { state: 'complete', assetId: row.id, duplicate: false })
  })
}

test('an upload: sending, saving, processing on the server, ready', async ({ page }) => {
  const m = await mockLibrary(page, [])
  const row = makeRow(7, { fileName: 'beach.jpg', previewStatus: 'pending', variants: { original: 'o7' } })
  await mockUpload(page, m, row)
  const sent = await hold(page, '**/api/uploads/up-1/parts/1')
  const saved = await hold(page, '**/api/uploads/up-1/complete')
  await page.goto('/')
  await expect(page.getByRole('button', { name: 'Upload', exact: true })).toBeVisible()
  await page.locator('input[type=file]').first().setInputFiles({ name: 'beach.jpg', mimeType: 'image/jpeg', buffer: Buffer.alloc(1000, 7) })
  const status = page.locator('.upload-row .upload-status')
  await expect(status).toHaveText('Uploading')
  sent()
  await expect(status).toHaveText('Saving…')
  saved()
  await expect(status).toHaveText('Processing on the server')
  await expect(page.getByRole('heading', { name: 'Uploaded. Getting 1 file ready' })).toBeVisible()
  await expect(page.getByText(/This can take a minute or two. You can close this tab./)).toBeVisible()
  await expect(tile(page, 7).getByText('Processing…')).toBeVisible()
  await expectNoSeriousViolations(page)

  Object.assign(row, { previewStatus: 'ready', rev: 2, variants: { original: 'o7', thumb: 't7', preview: 'p7' } })
  m.changed.set(row.id, ++m.seq)
  await expect(status).toHaveText('Ready', { timeout: 15_000 })
  await expect(page.getByRole('heading', { name: 'Uploads finished' })).toBeVisible()
  await expect(page.getByTestId('upload-live')).toContainText('The server is done preparing your uploaded files.')
  await expect(tile(page, 7).locator('img.is-loaded')).toBeVisible()
})
