import { expect as baseExpect, test, type Page } from '@playwright/test'
import { expectNoSeriousViolations } from './a11y'
import { library, loaded, mockLibrary, type Mock } from './libraryMock'

// The Trash page and the storage meter (OP-031), against the mocked server.

const expect = baseExpect.configure({ timeout: 15_000 })
test.describe.configure({ timeout: 90_000 })

const grid = (page: Page) => page.getByRole('grid')
const cell = (page: Page, name: string) => grid(page).getByRole('gridcell', { name: new RegExp(`^${name} `) })
const bar = (page: Page) => page.getByRole('toolbar', { name: 'Selection actions' })
const toast = (page: Page) => page.locator('.toast')
const sidebar = (page: Page) => page.getByRole('navigation', { name: 'Library', exact: true })
const usageRequests = (m: Mock) => m.requests.filter((r) => r.path === '/api/storage/usage').length

/** Moves the rows with these numbers (IMG_000n) into the trash, oldest trashed first. */
function trashRows(m: Mock, numbers: number[]) {
  for (const n of numbers) {
    const id = `a${String(n).padStart(5, '0')}`
    const row = m.rows.find((r) => r.id === id)!
    m.rows = m.rows.filter((r) => r !== row)
    m.trashed.push(row)
  }
}

/**
 * Focus never lands on the page behind a modal dialog: it is in the dialog, or (when Tab runs off its end) handed to the
 * browser's own UI, which leaves the document without a focused element.
 */
const focusContained = (page: Page) =>
  page.evaluate(() => {
    const el = document.activeElement
    return el === document.body || el === null || !!el.closest('dialog')
  })

test('lists the trash: days left on every tile, the header, a sidebar entry, no serious a11y violations', async ({ page }) => {
  const m = await mockLibrary(page, library(6))
  trashRows(m, [1, 2, 3])
  m.daysLeft.set('a00001', 1)
  m.daysLeft.set('a00002', 12)
  await page.goto('/trash')
  await expect(page.getByRole('heading', { level: 1, name: 'Trash' })).toBeVisible()
  await expect(grid(page).getByRole('gridcell')).toHaveCount(3)
  // Newest trashed first (the mock trashed 1, 2, 3 in that order).
  await expect(cell(page, 'IMG_0003')).toContainText('30 days left')
  await expect(cell(page, 'IMG_0002')).toContainText('12 days left')
  await expect(cell(page, 'IMG_0001')).toContainText('1 day left')
  await expect(page.getByText('Photos are deleted for good after 30 days.')).toBeVisible()
  await expect(page.getByText('3 items · 3.6 MB stored')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Empty Trash' })).toBeVisible()
  await expect(sidebar(page).getByRole('link', { name: 'Trash' })).toHaveAttribute('aria-current', 'page')
  await expectNoSeriousViolations(page)
  // Thumbnails of trashed photos load (the owner can read them).
  await expect.poll(() => m.thumbs.length).toBeGreaterThanOrEqual(3)
})

test('Delete forever: the confirm dialog traps focus, Escape cancels, and keyboard confirms', async ({ page }) => {
  const m = await mockLibrary(page, library(5))
  trashRows(m, [1, 2, 3])
  await page.goto('/trash')
  await expect(grid(page).getByRole('gridcell')).toHaveCount(3)
  await cell(page, 'IMG_0003').focus()
  await page.keyboard.press('Space')
  await page.keyboard.press('ArrowRight')
  await page.keyboard.press('Space')
  await expect(page.getByText('2 selected', { exact: true })).toBeVisible()

  const opener = bar(page).getByRole('button', { name: 'Delete forever' })
  await opener.focus()
  await page.keyboard.press('Enter')
  const dialog = page.getByRole('dialog', { name: 'Delete 2 photos forever?' })
  await expect(dialog).toBeVisible()
  await expect(dialog).toContainText('This can’t be undone.')
  await expectNoSeriousViolations(page)
  // Focus starts on the safe button and never reaches the page behind, going either way.
  await expect(dialog.getByRole('button', { name: 'Cancel' })).toBeFocused()
  for (let i = 0; i < 5; i++) {
    await page.keyboard.press('Tab')
    expect(await focusContained(page)).toBe(true)
  }
  for (let i = 0; i < 5; i++) {
    await page.keyboard.press('Shift+Tab')
    expect(await focusContained(page)).toBe(true)
  }
  // Escape cancels, nothing is sent, and focus returns to the button that opened it.
  await page.keyboard.press('Escape')
  await expect(dialog).toHaveCount(0)
  expect(m.requests.filter((r) => r.path === '/api/trash/purge')).toHaveLength(0)
  await expect(opener).toBeFocused()
  await expect(page.getByText('2 selected', { exact: true })).toBeVisible()

  // Again, then Tab to the destructive button and confirm with Enter.
  await page.keyboard.press('Enter')
  await expect(dialog).toBeVisible()
  await page.keyboard.press('Tab')
  await expect(dialog.getByRole('button', { name: 'Delete forever' })).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(dialog).toHaveCount(0)
  await expect(toast(page)).toContainText('Deleted 2 photos forever')
  await expect(grid(page).getByRole('gridcell')).toHaveCount(1)
  expect(m.requests.find((r) => r.path === '/api/trash/purge')!.body).toEqual({ assetIds: ['a00003', 'a00002'] })
  expect(m.trashed.map((r) => r.id)).toEqual(['a00001'])
})

test('Empty Trash names the count, can be cancelled with Escape, and leaves the empty state', async ({ page }) => {
  const m = await mockLibrary(page, library(4))
  trashRows(m, [1, 2, 3])
  await page.goto('/trash')
  await expect(grid(page).getByRole('gridcell')).toHaveCount(3)
  const opener = page.getByRole('button', { name: 'Empty Trash' })
  await opener.focus()
  await page.keyboard.press('Enter')
  const dialog = page.getByRole('dialog', { name: 'Empty Trash?' })
  await expect(dialog).toContainText('This deletes 3 photos forever. This can’t be undone.')
  await expect(dialog.getByRole('button', { name: 'Cancel' })).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(dialog).toHaveCount(0)
  await expect(opener).toBeFocused()
  expect(m.requests.filter((r) => r.path === '/api/trash/empty')).toHaveLength(0)

  await opener.click()
  await dialog.getByRole('button', { name: 'Empty Trash' }).click()
  await expect(page.getByRole('heading', { name: 'The Trash is empty' })).toBeVisible()
  await expect(page.getByText(/wait here for 30 days/)).toBeVisible()
  await expect(page.getByRole('button', { name: 'Empty Trash' })).toHaveCount(0)
  expect(m.trashed).toHaveLength(0)
  await expectNoSeriousViolations(page)
})

test('Restore from the selection bar: out of the list at once, back in the library through the change feed', async ({ page }) => {
  const m = await mockLibrary(page, library(4))
  trashRows(m, [1, 2])
  await page.goto('/trash')
  await expect(grid(page).getByRole('gridcell')).toHaveCount(2)
  await page.getByRole('checkbox', { name: 'Select IMG_0002' }).click()
  await expect(bar(page).getByRole('button')).toHaveText(['Restore', 'Delete forever', ''])
  await bar(page).getByRole('button', { name: 'Restore' }).click()
  await expect(toast(page)).toContainText('Restored 1 photo')
  await expect(grid(page).getByRole('gridcell')).toHaveCount(1)
  expect(m.requests.find((r) => r.path === '/api/assets/restore')!.body).toEqual({ assetIds: ['a00002'] })
  await sidebar(page).getByRole('link', { name: 'Photos' }).click()
  await expect(page.getByRole('heading', { level: 1, name: 'Photos' })).toBeVisible()
  await expect(page.getByRole('button', { name: /^Open / })).toHaveCount(3)
  await expect(page.getByRole('button', { name: 'Open IMG_0002' })).toBeVisible()
  // The count in the Trash followed.
  await sidebar(page).getByRole('link', { name: 'Trash' }).click()
  await expect(page.getByText(/^1 item · /)).toBeVisible()
})

test('a photo trashed in the library shows up in the Trash page without a reload', async ({ page }) => {
  const m = await mockLibrary(page, library(3))
  await page.goto('/trash')
  await expect(page.getByRole('heading', { name: 'The Trash is empty' })).toBeVisible()
  // Another tab moves a photo to the trash: the change feed says it is gone from the library.
  trashRows(m, [2])
  m.changed.set('a00002', ++m.seq)
  await expect(cell(page, 'IMG_0002')).toBeVisible()
  await expect(page.getByRole('heading', { name: 'The Trash is empty' })).toHaveCount(0)
})

test('the viewer opens read-only with Restore and Delete forever', async ({ page }) => {
  const m = await mockLibrary(page, library(3))
  trashRows(m, [1, 2])
  m.daysLeft.set('a00002', 3)
  await page.goto('/trash')
  await expect(grid(page).getByRole('gridcell')).toHaveCount(2)
  await page.getByRole('button', { name: 'Open IMG_0002' }).click()
  const viewer = page.getByRole('dialog', { name: 'IMG_0002' })
  await expect(viewer).toBeVisible()
  await expect(viewer).toContainText('3 days left')
  await expect(viewer.getByRole('button', { name: 'Restore' })).toBeVisible()
  await expect(viewer.getByRole('button', { name: /Favorite|Share|Move to Trash|Add to album/ })).toHaveCount(0)
  await expectNoSeriousViolations(page)

  // Delete forever from the viewer asks first; cancelling keeps the viewer open.
  await viewer.getByRole('button', { name: 'Delete forever' }).click()
  const confirm = page.getByRole('dialog', { name: 'Delete 1 photo forever?' })
  await expect(confirm).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(confirm).toHaveCount(0)
  await expect(viewer).toBeVisible()
  expect(m.requests.filter((r) => r.path === '/api/trash/purge')).toHaveLength(0)
  await viewer.getByRole('button', { name: 'Delete forever' }).click()
  await confirm.getByRole('button', { name: 'Delete forever' }).click()
  await expect(viewer).toHaveCount(0)
  await expect(grid(page).getByRole('gridcell')).toHaveCount(1)
  expect(m.requests.find((r) => r.path === '/api/trash/purge')!.body).toEqual({ assetIds: ['a00002'] })

  await page.getByRole('button', { name: 'Open IMG_0001' }).click()
  await page.getByRole('dialog', { name: 'IMG_0001' }).getByRole('button', { name: 'Restore' }).click()
  await expect(page.getByRole('heading', { name: 'The Trash is empty' })).toBeVisible()
  expect(m.requests.find((r) => r.path === '/api/assets/restore')!.body).toEqual({ assetIds: ['a00001'] })
})

test('pages through a long trash', async ({ page }) => {
  const m = await mockLibrary(page, library(250))
  trashRows(m, Array.from({ length: 250 }, (_, i) => i + 1))
  await page.goto('/trash')
  await expect.poll(() => loaded(page)).toBe(100)
  await expect(page.getByText(/^250 items · /)).toBeVisible()
  await page.keyboard.press('End')
  await expect.poll(() => loaded(page)).toBe(200)
  await page.keyboard.press('End')
  await expect.poll(() => loaded(page)).toBe(250)
  const pages = m.requests.filter((r) => r.path === '/api/trash')
  expect(pages.length).toBeGreaterThanOrEqual(3)
})

test('the storage meter: account page, sidebar line, refreshed after a purge and not polled', async ({ page }) => {
  const m = await mockLibrary(page, library(5))
  trashRows(m, [1, 2])
  await page.goto('/account')
  const panel = page.getByRole('region', { name: 'Storage' })
  await expect(panel.getByText('6 MB used')).toBeVisible()
  await expect(panel.getByText('Originals').locator('..')).toContainText('5 MB')
  await expect(panel.getByText('Previews and thumbnails').locator('..')).toContainText('1 MB')
  await expect(panel.getByText('In the Trash').locator('..')).toContainText('2 items, 2.4 MB')
  await expect(panel.getByText('Photos', { exact: true }).locator('..')).toContainText('3')
  await expect(panel.getByText('Videos', { exact: true }).locator('..')).toContainText('0')
  await expectNoSeriousViolations(page)
  // The sidebar says the same, from the same single request.
  await expect(page.getByText('6 MB used', { exact: true }).first()).toBeVisible()
  expect(usageRequests(m)).toBe(1)

  await panel.getByRole('link', { name: 'Open the Trash' }).click()
  await expect(page.getByRole('heading', { level: 1, name: 'Trash' })).toBeVisible()
  await page.getByRole('checkbox', { name: 'Select IMG_0001' }).click()
  await bar(page).getByRole('button', { name: 'Delete forever' }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Delete forever' }).click()
  // One refresh after the purge (coalesced), and the line follows.
  await expect.poll(() => usageRequests(m)).toBe(2)
  await expect(sidebar(page).locator('xpath=..').getByText('4.8 MB used')).toBeVisible()
  // No polling: nothing more while the page sits there.
  await page.waitForTimeout(3000)
  expect(usageRequests(m)).toBe(2)
})

test('the owner sees the server total on /admin/storage', async ({ page }) => {
  await mockLibrary(page, library(2), { role: 'owner' })
  await page.goto('/admin/storage')
  const panel = page.getByRole('region', { name: 'Whole server' })
  await expect(panel.getByText('7.2 MB used')).toBeVisible()
  await expect(panel.getByText('Libraries').locator('..')).toContainText('3')
  await expectNoSeriousViolations(page)
})

test.describe('on a phone', () => {
  test.use({ viewport: { width: 375, height: 812 } })

  test('the Trash is reached from the Account tab and works with touch-sized targets', async ({ page }) => {
    const m = await mockLibrary(page, library(3))
    trashRows(m, [1])
    await page.goto('/')
    await expect(page.getByRole('button', { name: 'Open IMG_0003' })).toBeVisible()
    await page.getByRole('navigation', { name: 'Library tabs' }).getByRole('link', { name: 'Account' }).click()
    await page.getByRole('region', { name: 'Storage' }).getByRole('link', { name: 'Open the Trash' }).click()
    await expect(page.getByRole('heading', { level: 1, name: 'Trash' })).toBeVisible()
    await expect(cell(page, 'IMG_0001')).toContainText('30 days left')
    await expectNoSeriousViolations(page)
    const empty = page.getByRole('button', { name: 'Empty Trash' })
    expect((await empty.boundingBox())!.height).toBeGreaterThanOrEqual(44)
    await empty.click()
    await expectNoSeriousViolations(page)
    await page.getByRole('dialog', { name: 'Empty Trash?' }).getByRole('button', { name: 'Cancel' }).click()
  })
})
