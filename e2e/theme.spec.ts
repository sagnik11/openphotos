import { existsSync, utimesSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { expect, test, type Page } from '@playwright/test'
import { expectNoSeriousViolations } from './a11y'
import { mockServer, newWorld } from './authMock'
import { makeRow, mockLibrary } from './libraryMock'
import { mockMap } from './mapMock'

// Light and dark (public/theme.js): the choice, following the device, the first paint, contrast on the real screens.

const html = (page: Page) => page.locator('html')
const barColor = (page: Page) => page.locator('meta[name=theme-color]').getAttribute('content')
const owner = () => newWorld({ sessionUserId: 'u-owner' })
const choice = (page: Page, name: string) => page.getByRole('radiogroup', { name: 'Appearance' }).getByRole('radio', { name })

test.describe('the choice', () => {
  test.use({ colorScheme: 'light' })

  test('follows the device until a theme is chosen, and is kept', async ({ page }) => {
    await mockServer(page, owner())
    await page.goto('/account')
    await expect(choice(page, 'Same as this device')).toHaveAttribute('aria-checked', 'true')
    await expect(html(page)).toHaveAttribute('data-theme', 'light')

    await page.emulateMedia({ colorScheme: 'dark' })
    await expect(html(page)).toHaveAttribute('data-theme', 'dark')
    expect(await barColor(page)).toBe('#0f141d')
    await page.emulateMedia({ colorScheme: 'light' })
    await expect(html(page)).toHaveAttribute('data-theme', 'light')
    expect(await barColor(page)).toBe('#f9f8f2')

    await choice(page, 'Dark').click()
    await expect(html(page)).toHaveAttribute('data-theme', 'dark')
    await page.reload()
    await expect(choice(page, 'Dark')).toHaveAttribute('aria-checked', 'true')
    await expect(html(page)).toHaveAttribute('data-theme', 'dark')

    await choice(page, 'Light').click()
    await page.emulateMedia({ colorScheme: 'dark' })
    await expect(html(page)).toHaveAttribute('data-theme', 'light')
    await choice(page, 'Same as this device').click()
    await expect(html(page)).toHaveAttribute('data-theme', 'dark')
  })

  test('reaches the other open tabs', async ({ page, context }) => {
    await mockServer(page, owner())
    await page.goto('/account')
    const other = await context.newPage()
    await other.goto('/')
    await expect(other.locator('html')).toHaveAttribute('data-theme', 'light')
    await choice(page, 'Dark').click()
    await expect(other.locator('html')).toHaveAttribute('data-theme', 'dark')
    await choice(page, 'Same as this device').click()
    await expect(other.locator('html')).toHaveAttribute('data-theme', 'light')
  })

  test('works with storage blocked', async ({ page }) => {
    await page.addInitScript(() => {
      Object.defineProperty(window, 'localStorage', {
        get: () => {
          throw new DOMException('blocked', 'SecurityError')
        },
      })
    })
    const errors: string[] = []
    page.on('pageerror', (error) => errors.push(error.message))
    await mockServer(page, owner())
    await page.goto('/account')
    await choice(page, 'Dark').click()
    await expect(html(page)).toHaveAttribute('data-theme', 'dark')
    await expect(choice(page, 'Dark')).toHaveAttribute('aria-checked', 'true')
    await page.getByRole('link', { name: 'Export', exact: false }).first().click()
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
    await expect(html(page)).toHaveAttribute('data-theme', 'dark')
    expect(errors).toEqual([])
  })
})

test('the theme is set before anything is painted', async ({ page }) => {
  await page.emulateMedia({ colorScheme: 'dark' })
  await page.addInitScript(() => {
    new MutationObserver((_records, observer) => {
      if (!document.body) return
      observer.disconnect()
      ;(window as unknown as { atFirst?: string }).atFirst = document.documentElement.dataset.theme ?? 'none'
    }).observe(document, { childList: true, subtree: true })
  })
  await page.goto('/')
  expect(await page.evaluate(() => (window as unknown as { atFirst?: string }).atFirst)).toBe('dark')
  await expect(page.locator('body')).toBeVisible()
})

/**
 * The contrast of the focus ring of what has focus against what is behind it, from the colours as painted. The
 * background is the nearest ancestor's that has one.
 */
function focusContrast(page: Page) {
  return page.evaluate(() => {
    const context = document.createElement('canvas').getContext('2d', { willReadFrequently: true })!
    const rgba = (color: string) => {
      context.clearRect(0, 0, 1, 1)
      context.fillStyle = color
      context.fillRect(0, 0, 1, 1)
      return context.getImageData(0, 0, 1, 1).data
    }
    const luminance = (data: Uint8ClampedArray) => {
      const [r, g, b] = [...data.slice(0, 3)].map((v) => (v / 255 <= 0.04045 ? v / 255 / 12.92 : ((v / 255 + 0.055) / 1.055) ** 2.4))
      return 0.2126 * r + 0.7152 * g + 0.0722 * b
    }
    const focused = document.activeElement as HTMLElement
    const style = getComputedStyle(focused)
    if (style.outlineStyle === 'none') return 0
    let behind = focused.parentElement
    while (behind && rgba(getComputedStyle(behind).backgroundColor)[3] < 128) behind = behind.parentElement
    const [a, b] = [luminance(rgba(style.outlineColor)), luminance(rgba(getComputedStyle(behind ?? document.documentElement).backgroundColor))]
    return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05)
  })
}

test('forced colours: the focus ring is still there', async ({ page }) => {
  await page.emulateMedia({ forcedColors: 'active', colorScheme: 'dark' })
  await mockServer(page, newWorld())
  await page.goto('/sign-in')
  await page.getByRole('textbox').first().focus()
  expect(await page.evaluate(() => getComputedStyle(document.activeElement!).outlineStyle)).toBe('solid')
})

for (const theme of ['light', 'dark'] as const) {
  test.describe(`contrast, ${theme}`, () => {
    test.use({ colorScheme: theme })
    test.beforeEach(async ({ page }) => {
      await page.emulateMedia({ reducedMotion: 'reduce' })
    })

    test('the library and its views, the viewer, menus, dialogs, albums, Trash', async ({ page }) => {
      // Nine scans of whole pages in one test.
      test.setTimeout(180_000)
      await mockLibrary(page, Array.from({ length: 8 }, (_, i) => makeRow(i + 1)))
      await page.goto('/')
      await expect(page.locator('[role=gridcell]').first()).toBeVisible()
      await expectNoSeriousViolations(page)
      for (const view of ['List', 'Bento']) {
        await page.getByRole('radiogroup', { name: 'View' }).getByRole('radio', { name: view }).click()
        await expectNoSeriousViolations(page)
      }
      await page.getByRole('button', { name: 'Upload' }).click()
      await expectNoSeriousViolations(page)
      await page.keyboard.press('Escape')
      await page.keyboard.press('?')
      await expect(page.getByRole('dialog')).toBeVisible()
      await expectNoSeriousViolations(page)
      await page.keyboard.press('Escape')
      await page.goto(`/?open=${makeRow(1).id}`)
      await expect(page.getByRole('dialog')).toBeVisible()
      await expectNoSeriousViolations(page)
      for (const path of ['/albums', '/trash']) {
        await page.goto(path)
        await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
        await expect(page.locator('.loading')).toHaveCount(0)
        await expectNoSeriousViolations(page)
      }
    })

    test('the map and its controls', async ({ page, browserName }) => {
      const webgl = await page.evaluate(() => {
        const canvas = document.createElement('canvas')
        return !!(canvas.getContext('webgl2') ?? canvas.getContext('webgl'))
      })
      test.skip(!webgl, `headless ${browserName} has no WebGL here, so there is no map to look at`)
      const m = await mockLibrary(page, [1, 2].map((n) => makeRow(n, { location: { lat: 48.8, lon: 2.2 + n / 4 }, hasLocation: true })))
      await mockMap(page, m)
      const style = page.waitForRequest(/\/api\/maps\/style\.json/)
      await page.goto('/map')
      expect((await style).url().includes('theme=dark')).toBe(theme === 'dark')
      await expect(page.getByRole('button', { name: 'Zoom in' })).toBeVisible()
      await expectNoSeriousViolations(page)
    })

    test('Account and Admin, with a focus ring that shows', async ({ page }) => {
      await mockServer(page, newWorld({ sessionUserId: 'u-owner', storage: { provider: 's3', bucket: 'photos' } }))
      for (const path of ['/account', '/admin/users', '/admin/keys', '/admin/storage', '/import', '/export']) {
        await page.goto(path)
        await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
        await expect(page.locator('.loading')).toHaveCount(0)
        await expectNoSeriousViolations(page)
        for (let i = 0; i < 6; i++) {
          await page.keyboard.press('Tab')
          if (!(await page.evaluate(() => document.activeElement?.matches('button:focus-visible, a:focus-visible, input:focus-visible')))) continue
          // Polled: a ring that starts from a transparent outline is not there before the next frame.
          await expect.poll(() => focusContrast(page), `${path}, Tab ${i + 1}`).toBeGreaterThanOrEqual(3)
        }
      }
    })

    test('sign-in and setup', async ({ page }) => {
      await mockServer(page, newWorld())
      await page.goto('/sign-in')
      await expect(page.getByRole('heading', { level: 1, name: 'Sign in' })).toBeVisible()
      await expectNoSeriousViolations(page)
    })
  })
}

test.describe('dark screenshots', () => {
  // As e2e/visual.spec.ts: Chromium, against the platform's own baselines. A developer machine without one skips them.
  test.skip(({ browserName }) => browserName !== 'chromium', 'screenshots are generated on Chromium only')
  test.use({ colorScheme: 'dark' })

  const fixture = (name: string) => fileURLToPath(new URL(`./fixtures/${name}`, import.meta.url))

  // Their date is the file's: a fixed one, or the info panel wraps on some days (see e2e/visual.spec.ts).
  test.beforeAll(() => {
    for (const [name, date] of [['sunset.png', '2024-05-05T12:00:00Z'], ['forest.png', '2024-05-05T11:00:00Z']] as const) {
      utimesSync(fixture(name), new Date(date), new Date(date))
    }
  })

  test('the library, the viewer and the Account page', async ({ page }, info) => {
    // `--update-snapshots=all` writes them.
    test.skip(!process.env.CI && !existsSync(info.snapshotPath('dark-photos.png')) && info.config.updateSnapshots !== 'all', `no ${process.platform} baseline yet`)
    // Soft: one run says of all three whether they changed, and keeps each picture.
    const shot = { animations: 'disabled', caret: 'hide', maxDiffPixelRatio: 0.002 } as const
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await page.goto('/')
    await page.locator('input[type=file]').setInputFiles([fixture('sunset.png'), fixture('forest.png')])
    await expect(page.getByRole('button', { name: /^Open / })).toHaveCount(2)
    await expect(page.getByRole('status')).toHaveCount(0, { timeout: 10_000 })
    await page.waitForFunction(() => [...document.images].every((img) => img.complete && img.naturalWidth > 0))
    await expect.soft(page).toHaveScreenshot('dark-photos.png', { ...shot, mask: [page.locator('.timeline h2, .timeline h3')] })
    await page.getByRole('button', { name: /^Open / }).first().click()
    await expect(page.locator('.zoom-stage')).toHaveAttribute('data-ready', 'true')
    await expect.soft(page).toHaveScreenshot('dark-viewer.png', { ...shot, mask: [page.locator('.lightbox-title p'), page.locator('.info-row--date dd')] })
    await mockServer(page, owner())
    await page.goto('/account')
    await expect(choice(page, 'Same as this device')).toBeVisible()
    await expect(page.locator('.loading')).toHaveCount(0)
    // Beside the sidebar, whose entries are not what this is about.
    await expect.soft(page).toHaveScreenshot('dark-account.png', { ...shot, clip: { x: 248, y: 0, width: 1032, height: 720 } })
  })
})
