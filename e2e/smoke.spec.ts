import { fileURLToPath } from 'node:url'
import { expect, test } from '@playwright/test'
import { expectNoSeriousViolations } from './a11y'

const fixture = (name: string) => fileURLToPath(new URL(`./fixtures/${name}`, import.meta.url))

test('loads with an empty library', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByRole('heading', { level: 1, name: 'Photos' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Your library is quiet' })).toBeVisible()
  await expectNoSeriousViolations(page)
})

test('adds a photo, shows its card, opens the viewer and persists', async ({ page }) => {
  await page.goto('/')
  await page.locator('input[type=file]').setInputFiles([fixture('sunset.png'), fixture('notes.txt')])

  await expect(page.getByRole('button', { name: 'Open sunset' })).toBeVisible()
  await expect(page.getByRole('button', { name: /^Open / })).toHaveCount(1)

  await page.getByRole('button', { name: 'Open sunset' }).click()
  const viewer = page.getByRole('dialog', { name: 'sunset' })
  await expect(viewer).toBeVisible()

  await viewer.getByRole('button', { name: 'Close photo' }).click()
  await expect(viewer).toHaveCount(0)

  await page.reload()
  await expect(page.getByRole('button', { name: 'Open sunset' })).toBeVisible()
})
