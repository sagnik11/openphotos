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
