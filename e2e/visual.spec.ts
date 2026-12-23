import { existsSync, utimesSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { expect, test, type Locator, type Page, type TestInfo } from '@playwright/test'

// Visual regression guard for the main screens (OP-009). Chromium only: pixel output differs per engine.
// Baselines are platform-specific (visual.spec.ts-snapshots/<name>-chromium-<platform>.png).
// Locally, a platform with no baseline skips these tests (fonts differ per OS, so another platform's images
// would only produce noise). In CI a missing baseline fails, so the Linux set cannot be forgotten.
// Update them on purpose with: npx playwright test e2e/visual.spec.ts --project=chromium --update-snapshots

const fixture = (name: string) => fileURLToPath(new URL(`./fixtures/${name}`, import.meta.url))

test.skip(({ browserName }) => browserName !== 'chromium', 'screenshots are generated on Chromium only')

/**
 * Without a date of their own these photos take the file's, which is when the repository was checked out. A long one
 * ("Wednesday, December 23, 2026 at 10:00 AM") takes two lines in the info panel and moves everything below it.
 */
test.beforeAll(() => {
  for (const [name, date] of [['sunset.png', '2024-05-05T12:00:00Z'], ['forest.png', '2024-05-05T11:00:00Z']] as const) {
    utimesSync(fixture(name), new Date(date), new Date(date))
  }
})

async function addTwoPhotos(page: Page) {
  await page.goto('/')
  await page.locator('input[type=file]').setInputFiles([fixture('sunset.png'), fixture('forest.png')])
  await expect(page.getByRole('button', { name: /^Open / })).toHaveCount(2)
  // Wait for the toast to leave and the images to decode so the frame is stable.
  await expect(page.getByRole('status')).toHaveCount(0, { timeout: 10_000 })
  await page.waitForFunction(() => [...document.images].every((img) => img.complete && img.naturalWidth > 0))
}

const shot = { animations: 'disabled', caret: 'hide', maxDiffPixelRatio: 0.002 } as const

/** Takes the screenshot, or skips on a developer machine whose platform has no committed baseline. */
async function look(page: Page, info: TestInfo, name: string, options: { mask?: Locator[] } = {}) {
  const baseline = info.snapshotPath(name)
  test.skip(!process.env.CI && !existsSync(baseline), `no ${process.platform} baseline yet (${name})`)
  await expect(page).toHaveScreenshot(name, { ...shot, ...options })
}


test.beforeEach(async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
})

test('empty Photos', async ({ page }, info) => {
  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Your library is quiet' })).toBeVisible()
  await page.evaluate(() => document.fonts.ready)
  await look(page, info, 'photos-empty.png')
})

test('Photos with two images', async ({ page }, info) => {
  await addTwoPhotos(page)
  await look(page, info, 'photos-two.png')
})

test('viewer open', async ({ page }, info) => {
  await addTwoPhotos(page)
  await page.getByRole('button', { name: /^Open / }).first().click()
  await expect(page.getByRole('dialog')).toBeVisible()
  // The zoomable stage (a lazy chunk) is in place and the picture is laid out.
  await expect(page.getByRole('group', { name: 'Zoom' })).toBeVisible()
  await expect(page.locator('.zoom-stage')).toHaveAttribute('data-ready', 'true')
  // The date lines show the file's modified time, which varies between machines.
  await look(page, info, 'viewer.png', { mask: [page.locator('.lightbox-title p'), page.locator('.info-row--date dd')] })
})

test('Albums', async ({ page }, info) => {
  await addTwoPhotos(page)
  await page.getByRole('navigation', { name: 'Library', exact: true }).getByRole('link', { name: 'Albums' }).click()
  await expect(page.getByRole('heading', { level: 1, name: 'Albums' })).toBeVisible()
  await look(page, info, 'albums.png')
})

test.describe('mobile 375px', () => {
  test.use({ viewport: { width: 375, height: 812 } })

  test('Photos on a phone', async ({ page }, info) => {
    await addTwoPhotos(page)
    await look(page, info, 'mobile-photos.png')
  })

  test('empty Photos on a phone', async ({ page }, info) => {
    await page.goto('/')
    await expect(page.getByRole('heading', { name: 'Your library is quiet' })).toBeVisible()
    await look(page, info, 'mobile-empty.png')
  })
})
