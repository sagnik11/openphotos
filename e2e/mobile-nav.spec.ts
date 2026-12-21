import { fileURLToPath } from 'node:url'
import { expect, test, type Page } from '@playwright/test'
import { expectNoSeriousViolations } from './a11y'

const fixture = (name: string) => fileURLToPath(new URL(`./fixtures/${name}`, import.meta.url))

test.use({ viewport: { width: 375, height: 812 } })

const tabs = (page: Page) => page.getByRole('navigation', { name: 'Library tabs' })
const heading = (page: Page, name: string) => page.getByRole('heading', { level: 1, name })

test('tab bar replaces the sidebar on a phone and navigates', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByRole('navigation', { name: 'Library', exact: true })).toBeHidden()
  await expect(tabs(page)).toBeVisible()
  await expect(tabs(page).getByRole('link', { name: 'Photos' })).toHaveAttribute('aria-current', 'page')

  for (const link of await tabs(page).getByRole('link').all()) {
    const box = (await link.boundingBox())!
    expect(box.height).toBeGreaterThanOrEqual(44)
    expect(box.width).toBeGreaterThanOrEqual(44)
  }

  await tabs(page).getByRole('link', { name: 'Favorites' }).click()
  await expect(page).toHaveURL(/\/favorites$/)
  await expect(heading(page, 'Favorites')).toBeVisible()
  await expect(tabs(page).getByRole('link', { name: 'Favorites' })).toHaveAttribute('aria-current', 'page')

  await tabs(page).getByRole('link', { name: 'Albums' }).click()
  await expect(page).toHaveURL(/\/albums$/)
  await expect(heading(page, 'Albums')).toBeVisible()
  await expectNoSeriousViolations(page)

  await page.goBack()
  await expect(heading(page, 'Favorites')).toBeVisible()
})

test('deep links survive a reload and the viewer follows the URL', async ({ page }) => {
  await page.goto('/')
  await page.locator('input[type=file]').setInputFiles([fixture('sunset.png')])
  await page.getByRole('button', { name: 'Open sunset' }).click()
  await expect(page).toHaveURL(/\?open=/)
  await expect(page.getByRole('dialog', { name: 'sunset' })).toBeVisible()

  await page.reload()
  await expect(page.getByRole('dialog', { name: 'sunset' })).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.getByRole('dialog')).toHaveCount(0)

  await page.goto('/albums')
  await expect(heading(page, 'Albums')).toBeVisible()
  await page.reload()
  await expect(heading(page, 'Albums')).toBeVisible()
  await expect(tabs(page).getByRole('link', { name: 'Albums' })).toHaveAttribute('aria-current', 'page')
  await expectNoSeriousViolations(page)
})

test('unknown paths show the 404 page, not a blank screen', async ({ page }) => {
  const response = await page.goto('/no/such/page')
  expect(response?.status()).toBe(200)
  await expect(heading(page, 'Page not found')).toBeVisible()
  await expectNoSeriousViolations(page)
  await page.getByRole('link', { name: 'Go to Photos' }).click()
  await expect(heading(page, 'Photos')).toBeVisible()
})

test('touch targets: viewer close and selection clear are at least 44px', async ({ page }) => {
  await page.goto('/')
  await page.locator('input[type=file]').setInputFiles([fixture('sunset.png'), fixture('forest.png')])
  await expect(page.getByRole('button', { name: /^Open / })).toHaveCount(2)

  await page.getByRole('checkbox', { name: 'Select sunset' }).click()
  const clear = page.getByRole('button', { name: 'Clear selection' })
  const clearBox = (await clear.boundingBox())!
  expect(clearBox.width).toBeGreaterThanOrEqual(44)
  expect(clearBox.height).toBeGreaterThanOrEqual(44)
  await clear.click()
  await expect(clear).toHaveCount(0)

  await page.getByRole('button', { name: 'Open sunset' }).click()
  const close = page.getByRole('dialog', { name: 'sunset' }).getByRole('button', { name: 'Close photo' })
  const closeBox = (await close.boundingBox())!
  expect(closeBox.width).toBeGreaterThanOrEqual(44)
  expect(closeBox.height).toBeGreaterThanOrEqual(44)
})

test.describe('desktop 1280px', () => {
  test.use({ viewport: { width: 1280, height: 800 } })

  test('the sidebar shows and the tab bar is hidden', async ({ page }) => {
    await page.goto('/')
    await expect(page.getByRole('navigation', { name: 'Library', exact: true })).toBeVisible()
    await expect(tabs(page)).toBeHidden()
  })
})

test.describe('phone 375px', () => {
  test.use({ viewport: { width: 375, height: 812 } })

  test('the tab bar shows and the sidebar is hidden', async ({ page }) => {
    await page.goto('/')
    await expect(tabs(page)).toBeVisible()
    await expect(page.getByRole('navigation', { name: 'Library', exact: true })).toBeHidden()
  })
})
