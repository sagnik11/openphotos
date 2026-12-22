import { expect as baseExpect, test, type Page } from '@playwright/test'
import { expectNoSeriousViolations } from './a11y'
import { albumOrder, idOf, library, mockLibrary, nOf, type Mock } from './libraryMock'

// Finishing albums (OP-041) against the mocked server: the Album filter, dropping photos on an album in the sidebar,
// and the manual order by keyboard, by dialog and by drag.

const expect = baseExpect.configure({ timeout: 15_000 })
test.describe.configure({ timeout: 90_000 })

const GOA = '0194a000-0000-7000-8000-000000000001'
const PORTO = '0194a000-0000-7000-8000-000000000002'

const grid = (page: Page) => page.getByRole('grid')
const cell = (page: Page, n: number) => grid(page).getByRole('gridcell', { name: new RegExp(`^IMG_000${n} `) })
const bar = (page: Page) => page.getByRole('toolbar', { name: 'Selection actions' })
const toast = (page: Page) => page.locator('.toast')
const sidebarAlbum = (page: Page, name: string) => page.getByRole('list', { name: 'Albums' }).getByRole('link', { name })

/** The photos' numbers in the order the grid shows them. */
const shown = (page: Page) =>
  grid(page)
    .locator('[role="gridcell"][data-index]')
    .evaluateAll((cells) =>
      cells.sort((a, b) => Number(a.getAttribute('data-index')) - Number(b.getAttribute('data-index'))).map((c) => Number(c.getAttribute('data-id')!.slice(-12))),
    )
const stored = (m: Mock) => albumOrder(m, m.albums[0]!).map(nOf)

async function setup(page: Page) {
  const m = await mockLibrary(page, library(6))
  m.albums.push(
    { id: GOA, name: 'Goa', members: new Set([1, 2, 3, 4].map((n) => idOf(n))) },
    { id: PORTO, name: 'Porto', members: new Set([idOf(6)]) },
  )
  return m
}

test('the Album filter narrows the library, lives in the URL and clears from its chip', async ({ page }) => {
  await setup(page)
  await page.goto('/')
  await expect(cell(page, 6)).toBeVisible()
  await page.getByRole('toolbar', { name: 'Filters' }).getByRole('button', { name: /^Album/ }).click()
  const panel = page.getByRole('dialog', { name: 'Album' })
  await expect(panel.getByRole('checkbox', { name: /^Goa/ })).toBeVisible()
  await expectNoSeriousViolations(page)
  await panel.getByRole('checkbox', { name: /^Goa/ }).check()
  await expect(page).toHaveURL(new RegExp(`album=${GOA}`))
  await expect.poll(() => shown(page)).toEqual([4, 3, 2, 1])
  await page.reload()
  await expect.poll(() => shown(page)).toEqual([4, 3, 2, 1])
  await page.getByRole('group', { name: 'Active filters' }).getByRole('button', { name: /Goa/ }).click()
  await expect.poll(() => shown(page)).toEqual([6, 5, 4, 3, 2, 1])
  // An album's own page has the header, not the filter.
  await sidebarAlbum(page, 'Goa').click()
  await expect(page.getByRole('heading', { level: 1, name: 'Goa' })).toBeVisible()
  await expect(page.getByRole('toolbar', { name: 'Filters' }).getByRole('button', { name: /^Album/ })).toHaveCount(0)
})

test('photos dragged onto an album in the sidebar are added to it', async ({ page }) => {
  const m = await setup(page)
  await page.goto('/')
  await page.getByRole('checkbox', { name: 'Select IMG_0005' }).click()
  await page.getByRole('checkbox', { name: 'Select IMG_0004' }).click()
  await cell(page, 5).dragTo(sidebarAlbum(page, 'Porto'))
  await expect(toast(page)).toContainText('Added 2 photos to Porto')
  expect([...m.albums[1]!.members].map(nOf).sort()).toEqual([4, 5, 6])
  // One that is not selected goes alone.
  await cell(page, 1).dragTo(sidebarAlbum(page, 'Porto'))
  await expect(toast(page)).toContainText('Added 1 photo to Porto')
  await expectNoSeriousViolations(page)
})

test('album order: keys, the Move dialog and dragging reorder, and the viewer follows', async ({ page }) => {
  const m = await setup(page)
  await page.goto(`/albums/${GOA}?sort=album`)
  await expect.poll(() => shown(page)).toEqual([1, 2, 3, 4])

  await cell(page, 1).focus()
  await page.keyboard.press('Control+Shift+ArrowRight')
  await expect.poll(() => shown(page)).toEqual([2, 1, 3, 4])
  await expect(cell(page, 1)).toBeFocused()
  await page.keyboard.press('Control+Shift+End')
  await expect.poll(() => shown(page)).toEqual([2, 3, 4, 1])
  await expect(cell(page, 1)).toBeFocused()
  await expect.poll(() => stored(m)).toEqual([2, 3, 4, 1])

  await page.getByRole('checkbox', { name: 'Select IMG_0003' }).click()
  await page.getByRole('checkbox', { name: 'Select IMG_0004' }).click()
  await bar(page).getByRole('button', { name: 'Move', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: 'Move 2 photos' })
  await dialog.getByRole('button', { name: 'To the start' }).click()
  await expect(dialog.getByRole('status')).toHaveText('Moved to position 1 of 4.')
  await expectNoSeriousViolations(page)
  await dialog.getByRole('button', { name: 'Done' }).click()
  await expect.poll(() => shown(page)).toEqual([3, 4, 2, 1])
  await bar(page).getByRole('button', { name: 'Clear selection' }).click()

  // Drop on the right half of a tile: behind it.
  const box = (await cell(page, 2).boundingBox())!
  await cell(page, 3).hover()
  await page.mouse.down()
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2, { steps: 4 })
  await page.mouse.move(box.x + box.width - 5, box.y + box.height / 2, { steps: 4 })
  // A line shows where it will land.
  const mark = () => page.evaluate(() => {
    const at = document.querySelector('.timeline [data-drop="after"]')
    return at && getComputedStyle(at, '::after').width
  })
  await expect.poll(mark).toBe('4px')
  await page.mouse.up()
  await expect.poll(() => shown(page)).toEqual([4, 2, 3, 1])
  await expect.poll(() => stored(m)).toEqual([4, 2, 3, 1])

  await page.reload()
  await expect.poll(() => shown(page)).toEqual([4, 2, 3, 1])
  await page.getByRole('button', { name: 'Open IMG_0004' }).click()
  await page.getByRole('dialog', { name: 'IMG_0004' }).getByRole('button', { name: 'Next photo' }).click()
  await expect(page.getByRole('dialog', { name: 'IMG_0002' })).toBeVisible()
})
