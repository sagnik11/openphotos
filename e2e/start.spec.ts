import { expect, test, type Page, type Route } from '@playwright/test'
import { expectNoSeriousViolations } from './a11y'
import { mockServer, newWorld } from './authMock'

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
