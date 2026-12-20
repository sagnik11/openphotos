import { fileURLToPath } from 'node:url'
import { expect, test, type Page } from '@playwright/test'

// Visual regression guard for the main screens (OP-009). Chromium only: pixel output differs per engine.
// Baselines are platform-specific (visual.spec.ts-snapshots/<name>-chromium-<platform>.png).
// Update them on purpose with: npx playwright test e2e/visual.spec.ts --project=chromium --update-snapshots

const fixture = (name: string) => fileURLToPath(new URL(`./fixtures/${name}`, import.meta.url))

test.skip(({ browserName }) => browserName !== 'chromium', 'screenshots are generated on Chromium only')

async function addTwoPhotos(page: Page) {
  await page.goto('/')
  await page.locator('input[type=file]').setInputFiles([fixture('sunset.png'), fixture('forest.png')])
  await expect(page.getByRole('button', { name: /^Open / })).toHaveCount(2)
  // Wait for the toast to leave and the images to decode so the frame is stable.
  await expect(page.getByRole('status')).toHaveCount(0, { timeout: 10_000 })
  await page.waitForFunction(() => [...document.images].every((img) => img.complete && img.naturalWidth > 0))
}

const shot = { animations: 'disabled', caret: 'hide', maxDiffPixelRatio: 0.002 } as const

test.beforeEach(async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
})

test('empty Photos', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Your library is quiet' })).toBeVisible()
  await page.evaluate(() => document.fonts.ready)
  await expect(page).toHaveScreenshot('photos-empty.png', shot)
})

test('Photos with two images', async ({ page }) => {
  await addTwoPhotos(page)
  await expect(page).toHaveScreenshot('photos-two.png', shot)
})

test('viewer open', async ({ page }) => {
  await addTwoPhotos(page)
  await page.getByRole('button', { name: /^Open / }).first().click()
  await expect(page.getByRole('dialog')).toBeVisible()
  // The date line shows the file's modified time, which varies between machines.
  await expect(page).toHaveScreenshot('viewer.png', { ...shot, mask: [page.locator('.lightbox-info p')] })
})

test('Albums', async ({ page }) => {
  await addTwoPhotos(page)
  await page.getByRole('navigation', { name: 'Library', exact: true }).getByRole('link', { name: 'Albums' }).click()
  await expect(page.getByRole('heading', { level: 1, name: 'Albums' })).toBeVisible()
  await expect(page).toHaveScreenshot('albums.png', shot)
})

test.describe('mobile 375px', () => {
  test.use({ viewport: { width: 375, height: 812 } })

  test('Photos on a phone', async ({ page }) => {
    await addTwoPhotos(page)
    await expect(page).toHaveScreenshot('mobile-photos.png', shot)
  })

  test('empty Photos on a phone', async ({ page }) => {
    await page.goto('/')
    await expect(page.getByRole('heading', { name: 'Your library is quiet' })).toBeVisible()
    await expect(page).toHaveScreenshot('mobile-empty.png', shot)
  })
})
