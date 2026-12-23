import { expect, test, type Page, type Route } from '@playwright/test'
import { expectNoSeriousViolations } from './a11y'
import { mockServer, newWorld } from './authMock'
import { idOf, makeRow, mockLibrary } from './libraryMock'

// Opening the app while the server is slow, asleep or gone, and a server that has no bucket yet. The start screen's
// steps are the client's own requests, so the mock delays or refuses those.

/** The answer of Cloudflare's edge while a container starts: 503 with Retry-After, no body and no content type. */
const starting = (route: Route) => route.fulfill({ status: 503, headers: { 'Retry-After': '1' }, body: '' })

const step = (page: Page, name: string) => page.locator('.start-steps li', { hasText: name })

/** The browser-only library must not flash by: any of these would look like the person's own library, empty. */
const localLibrary = (page: Page) => page.getByText(/Your library is quiet|Stored on this device|Add photos/)

test('a slow server: named steps, never the browser-only library', async ({ page }) => {
  await mockServer(page, newWorld())
  let answerHealth = () => {}
  let answerSession = () => {}
  const health = new Promise<void>((resolve) => (answerHealth = resolve))
  const session = new Promise<void>((resolve) => (answerSession = resolve))
  await page.route('**/api/health', async (route) => (await health, route.fallback()))
  await page.route('**/api/auth/setup/status', async (route) => (await session, route.fallback()))
  await page.goto('/')
  await expect(step(page, 'Connecting to your server')).toHaveAttribute('data-state', 'running')
  await expect(step(page, 'Checking your sign-in')).toHaveAttribute('data-state', 'waiting')
  await expect(localLibrary(page)).toHaveCount(0)
  await expect(page.locator('input[type=file]')).toHaveCount(0)
  await expect(page.getByText(/This is taking longer than usual/)).toBeVisible({ timeout: 10_000 })
  await expectNoSeriousViolations(page)

  answerHealth()
  await expect(step(page, 'Connecting to your server')).toHaveAttribute('data-state', 'done')
  await expect(step(page, 'Checking your sign-in')).toHaveAttribute('data-state', 'running')
  await expect(localLibrary(page)).toHaveCount(0)
  answerSession()
  await expect(page.getByRole('heading', { level: 1, name: 'Sign in' })).toBeVisible()
})

test('a server that is starting: says so, keeps trying, and opens by itself', async ({ page }) => {
  await mockServer(page, newWorld({ sessionUserId: 'u-owner', storage: { provider: 's3', bucket: 'photos' } }))
  let up = false
  await page.route('**/api/health', (route) => (up ? route.fallback() : starting(route)))
  await page.goto('/')
  await expect(page.getByRole('status').getByText('Your server is starting. This can take a minute or two.')).toBeVisible()
  await expect(localLibrary(page)).toHaveCount(0)
  await expectNoSeriousViolations(page)
  up = true
  await expect(page.getByRole('heading', { level: 1, name: 'Photos' })).toBeVisible({ timeout: 10_000 })
})

test('no answer at all: which step failed, and Try again', async ({ page }) => {
  const world = await mockServer(page, newWorld({ health: 'down' }))
  await page.goto('/')
  await expect(page.getByText('No answer yet. Trying again.')).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Cannot reach your server' })).toBeVisible({ timeout: 15_000 })
  await expect(step(page, 'Connecting to your server')).toHaveAttribute('data-state', 'failed')
  await expect(localLibrary(page)).toHaveCount(0)
  await expectNoSeriousViolations(page)
  world.health = 'ok'
  await page.getByRole('button', { name: 'Try again' }).click()
  await expect(page.getByRole('heading', { level: 1, name: 'Sign in' })).toBeVisible()
})

test.describe('the photos that are asked for while the sign-in is still checked', () => {
  const tile = (page: Page, n: number) => page.locator(`[role=gridcell][data-id="${idOf(n)}"]`)

  /** Opens Photos with /api/me held back until the early answers, with photos 1 to 3, are in the page. */
  async function open(page: Page) {
    const m = await mockLibrary(page, [makeRow(1), makeRow(2), makeRow(3)])
    let answer: (reply?: { status: number; body: unknown }) => void = () => {}
    const reply = new Promise<{ status: number; body: unknown } | undefined>((resolve) => (answer = resolve))
    await page.route('**/api/me', async (route) => {
      const own = await reply
      if (own) await route.fulfill({ status: own.status, contentType: 'application/json', body: JSON.stringify(own.body) })
      else await route.fallback()
    })
    const early = ['/api/timeline/index', '/api/assets/query'].map((path) => page.waitForResponse((r) => new URL(r.url()).pathname === path))
    await page.goto('/')
    for (const response of await Promise.all(early)) await response.finished()
    await expect(step(page, 'Opening your library')).toHaveAttribute('data-state', 'running')
    await expect(page.locator('[data-id]')).toHaveCount(0)
    const asked = () => ['/api/timeline/index', '/api/assets/query'].map((path) => m.requests.filter((r) => r.path === path).length)
    expect(asked()).toEqual([1, 1])
    return { m, answer, asked }
  }

  test('are there at once, and are not asked for again', async ({ page }) => {
    const { m, answer, asked } = await open(page)
    answer()
    await expect(tile(page, 3).locator('img.is-loaded')).toBeVisible()
    await expect.poll(() => m.requests.some((r) => r.path === '/api/facets')).toBe(true)
    expect(asked()).toEqual([1, 1])
    expect(m.requests.filter((r) => r.path === '/api/assets/rows')).toHaveLength(0)
  })

  test('are dropped when the session turns out to be invalid', async ({ page }) => {
    const { answer } = await open(page)
    answer({ status: 401, body: { detail: { code: 'unauthenticated', message: 'Sign in.' } } })
    await expect(page.getByRole('heading', { level: 1, name: 'Sign in' })).toBeVisible()
    await expect(page.locator('[data-id]')).toHaveCount(0)
  })

  test('are dropped when another account is signed in: that one sees its own photos', async ({ page }) => {
    const { m, answer, asked } = await open(page)
    m.rows.splice(0, m.rows.length, makeRow(8), makeRow(9))
    const seen: string[] = []
    await page.exposeFunction('sawTile', (id: string) => seen.push(id))
    await page.evaluate(() => {
      const report = () => document.querySelectorAll<HTMLElement>('[data-id]').forEach((e) => void (window as unknown as { sawTile: (id: string) => void }).sawTile(e.dataset.id!))
      new MutationObserver(report).observe(document.body, { childList: true, subtree: true })
    })
    answer({ status: 200, body: { id: 'u2', email: 'o@example.com', displayName: 'Olga', role: 'member', libraryId: 'l2', createdAt: '2026-01-01T00:00:00Z' } })
    await expect(tile(page, 9)).toBeVisible()
    await expect(page.locator('[role=gridcell][data-id]')).toHaveCount(2)
    expect(asked()).toEqual([2, 2])
    expect([...new Set(seen)].sort()).toEqual([idOf(8), idOf(9)])
  })

  test('are dropped when the keys are not ready, and asked for again once they are', async ({ page }) => {
    let ready = false
    const { answer, asked } = await (async () => {
      const opening = open(page)
      await page.route('**/api/uploads', (route) =>
        ready ? route.fallback() : route.fulfill({ status: 409, contentType: 'application/json', body: JSON.stringify({ detail: { code: 'setup_incomplete', message: 'Finish setup first.' } }) }),
      )
      return opening
    })()
    answer()
    await expect(page.getByRole('heading', { name: 'The owner is finishing setup' })).toBeVisible()
    await expect(page.locator('[data-id]')).toHaveCount(0)
    ready = true
    await page.getByRole('button', { name: 'Check again' }).click()
    await expect(tile(page, 3)).toBeVisible()
    expect(asked()).toEqual([2, 2])
  })
})

test.describe('no bucket', () => {
  test('the owner connects one from the empty library', async ({ page }) => {
    const world = await mockServer(page, newWorld({ sessionUserId: 'u-owner' }))
    await page.goto('/')
    await expect(page.getByRole('heading', { name: 'No bucket is connected' })).toBeVisible()
    await expectNoSeriousViolations(page)

    // Files chosen anyway wait, and stay in the list while the bucket is connected.
    await page.locator('input[type=file]').first().setInputFiles({ name: 'beach.jpg', mimeType: 'image/jpeg', buffer: Buffer.alloc(1000, 7) })
    const panel = page.getByRole('region', { name: 'Uploads are waiting for a bucket' })
    await expect(panel.locator('.upload-status')).toHaveText('Waiting for a bucket')
    await expectNoSeriousViolations(page)
    await panel.getByRole('link', { name: 'Connect a bucket' }).click()
    await expect(page).toHaveURL(/\/admin\/storage$/)
    await expect(panel.getByText('beach.jpg')).toBeVisible()
    await panel.getByRole('button', { name: 'Collapse uploads' }).click()

    await page.getByLabel('Bucket name').fill('photos-bucket')
    await page.getByLabel('Access key ID').fill('key')
    await page.getByLabel('Secret access key').fill('secret')
    await page.getByRole('button', { name: 'Test connection' }).click()
    expect(world.requests.some((r) => r.path === '/api/uploads' && r.method === 'POST')).toBe(false)
    await page.getByRole('button', { name: 'Save bucket' }).click()
    await expect(page.getByRole('heading', { name: 'Connected bucket' })).toBeVisible()
    // The queue goes on by itself.
    await expect.poll(() => world.requests.some((r) => r.path === '/api/uploads' && r.method === 'POST')).toBe(true)
  })

  test('skipping the bucket in setup says what that means', async ({ page }) => {
    await mockServer(page, newWorld({ sessionUserId: 'u-owner' }))
    await page.goto('/setup/storage')
    await expect(page.getByText(/nobody can add photos/)).toBeVisible()
    await page.getByRole('link', { name: 'Skip for now' }).click()
    await expect(page.getByRole('heading', { level: 1, name: 'One thing is missing: a bucket' })).toBeFocused()
    await expectNoSeriousViolations(page)
    await page.getByRole('link', { name: 'Open my library' }).click()
    await expect(page.getByRole('heading', { name: 'No bucket is connected' })).toBeVisible()
  })
})

test.describe('what counts as "no server"', () => {
  const answers: Array<[string, (route: Route) => Promise<void>]> = [
    ['503, starting', (route) => route.fulfill({ status: 503, headers: { 'Retry-After': '10' }, body: '' })],
    ['502 from a proxy', (route) => route.fulfill({ status: 502, contentType: 'text/plain', body: '' })],
    ['500 with a page', (route) => route.fulfill({ status: 500, contentType: 'text/html', body: '<h1>Error</h1>' })],
    ['403 from something in front', (route) => route.fulfill({ status: 403, contentType: 'text/html', body: '<h1>Blocked</h1>' })],
    ['no answer', (route) => route.abort('connectionrefused')],
  ]
  for (const [name, answer] of answers) {
    test(`${name}: waits, gives up with Try again, and never opens the browser-only library`, async ({ page }) => {
      await page.clock.install()
      await mockServer(page, newWorld())
      let asked = 0
      let up = false
      await page.route('**/api/health', (route) => (asked++, up ? route.fallback() : answer(route)))
      await page.goto('/')
      const failed = page.getByRole('heading', { name: /Cannot reach your server|Your server has not started/ })
      // The app waits up to four minutes for a server that says it is starting: the clock runs ahead of the test's.
      await expect(async () => {
        await expect(localLibrary(page)).toHaveCount(0, { timeout: 100 })
        await page.clock.fastForward(10_000)
        await expect(failed).toBeVisible({ timeout: 100 })
      }).toPass({ timeout: 25_000, intervals: [20] })
      expect(asked).toBeGreaterThan(1)
      await expect(localLibrary(page)).toHaveCount(0)
      await expect(page.locator('input[type=file]')).toHaveCount(0)
      up = true
      await page.getByRole('button', { name: 'Try again' }).click()
      await expect(page.getByRole('heading', { level: 1, name: 'Sign in' })).toBeVisible()
    })
  }

  for (const [name, status, body] of [['a 404', 404, 'Not found'], ['the app itself, from a static host', 200, '<!doctype html><title>OpenPhotos</title>']] as const) {
    test(`${name}: the browser-only library opens`, async ({ page }) => {
      await page.route('**/api/health', (route) => route.fulfill({ status, contentType: 'text/html', body }))
      await page.goto('/')
      await expect(page.getByRole('button', { name: 'Add photos' }).first()).toBeVisible()
    })
  }
})
