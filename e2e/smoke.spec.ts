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
  await expect(page.getByRole('status')).toHaveText('1 photo added, 1 skipped (not an image)')

  await page.getByRole('button', { name: 'Open sunset' }).click()
  const viewer = page.getByRole('dialog', { name: 'sunset' })
  await expect(viewer).toBeVisible()

  await viewer.getByRole('button', { name: 'Close photo' }).click()
  await expect(viewer).toHaveCount(0)

  await page.reload()
  await expect(page.getByRole('button', { name: 'Open sunset' })).toBeVisible()
})

test('viewer: keyboard-only open, next, favorite and Esc', async ({ page }) => {
  await page.goto('/')
  await page.locator('input[type=file]').setInputFiles([fixture('sunset.png'), fixture('forest.png')])
  const cards = page.getByRole('button', { name: /^Open / })
  await expect(cards).toHaveCount(2)

  const first = cards.first()
  const firstName = (await first.getAttribute('aria-label'))!.replace('Open ', '')
  await first.focus()
  await page.keyboard.press('Enter')

  const viewer = page.getByRole('dialog')
  await expect(viewer).toBeVisible()
  await expect(viewer).toHaveAccessibleName(firstName)
  await expectNoSeriousViolations(page)

  await page.keyboard.press('ArrowRight')
  await expect(viewer).not.toHaveAccessibleName(firstName)
  const favorite = viewer.getByRole('button', { name: 'Favorite' })
  await expect(favorite).toHaveAttribute('aria-pressed', 'false')
  await favorite.focus()
  await page.keyboard.press('Enter')
  await expect(favorite).toHaveAttribute('aria-pressed', 'true')

  await page.keyboard.press('Escape')
  await expect(viewer).toHaveCount(0)
  // Focus goes back to the card that opened the viewer, not the one last viewed.
  await expect(first).toBeFocused()
})
