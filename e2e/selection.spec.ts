import { expect as baseExpect, test, type Page } from '@playwright/test'
import { expectNoSeriousViolations } from './a11y'
import { idOf, library, loaded, makeRow, mockLibrary } from './libraryMock'
import { mockSharing } from './sharingMock'

// Selection, the selection bar and albums on the server library (OP-040, OP-041 part), against the mocked server.

const expect = baseExpect.configure({ timeout: 15_000 })
test.describe.configure({ timeout: 90_000 })

const grid = (page: Page) => page.getByRole('grid')
/** A tile by its photo's name (its accessible name goes on with the date). */
const cell = (page: Page, name: string) => grid(page).getByRole('gridcell', { name: new RegExp(`^${name} `) })
const selected = (page: Page) => grid(page).locator('[role="gridcell"][aria-selected="true"]')
const bar = (page: Page) => page.getByRole('toolbar', { name: 'Selection actions' })
const toast = (page: Page) => page.locator('.toast')
const nav = (page: Page, name: RegExp) => page.getByRole('navigation', { name: 'Library', exact: true }).getByRole('link', { name })

test('keyboard: one tab stop, arrows, Space, Shift+arrows, Ctrl/Cmd+A and Escape, with a visible focus ring', async ({ page }) => {
  await mockLibrary(page, library(12))
  await page.goto('/')
  await expect(cell(page, 'IMG_0012')).toBeVisible()
  const top = (name: string) => cell(page, name).evaluate((el) => el.getBoundingClientRect().top)

  // Tab from the search field's neighbourhood lands on the grid's one tab stop, the first tile.
  await cell(page, 'IMG_0012').focus()
  await page.keyboard.press('ArrowRight')
  await expect(cell(page, 'IMG_0011')).toBeFocused()
  const ring = await cell(page, 'IMG_0011').evaluate((el) => getComputedStyle(el).outlineStyle)
  expect(ring).toBe('solid')
  // Down: the tile below in the next justified row (the nearest centre), and back up.
  await page.keyboard.press('ArrowDown')
  const below = page.locator('[role="gridcell"]:focus')
  expect(await below.evaluate((el) => el.getBoundingClientRect().top)).toBeGreaterThan(await top('IMG_0011'))
  await page.keyboard.press('ArrowUp')
  expect(await page.locator('[role="gridcell"]:focus').evaluate((el) => el.getBoundingClientRect().top)).toBe(await top('IMG_0011'))
  await cell(page, 'IMG_0011').focus()
  await page.keyboard.press('Space')
  await expect(cell(page, 'IMG_0011')).toHaveAttribute('aria-selected', 'true')
  await expect(page.getByText('1 selected', { exact: true })).toBeVisible()
  await page.keyboard.press('Shift+ArrowRight')
  await page.keyboard.press('Shift+ArrowRight')
  await expect(selected(page)).toHaveCount(3)
  await expect(page.getByText('3 selected', { exact: true })).toBeVisible()
  await expectNoSeriousViolations(page)

  // Only one tile is a tab stop; the tile's own buttons are not.
  expect(await grid(page).locator('[role="gridcell"][tabindex="0"]').count()).toBe(1)
  expect(await grid(page).locator('[role="gridcell"] button[tabindex="0"]').count()).toBe(0)

  await page.keyboard.press('ControlOrMeta+a')
  await expect(selected(page)).toHaveCount(12)
  await expect(page.getByText('12 selected', { exact: true })).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(selected(page)).toHaveCount(0)
  await expect(bar(page)).toHaveCount(0)

  // Enter opens the viewer on the focused tile; Escape closes it and focus comes back to the tile.
  await cell(page, 'IMG_0009').focus()
  await page.keyboard.press('Enter')
  await expect(page.getByRole('dialog', { name: 'IMG_0009' })).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(cell(page, 'IMG_0009')).toBeFocused()
})

test('mouse: the checkbox, Shift-click for a range, and clicks that select while selecting', async ({ page }) => {
  await mockLibrary(page, library(8))
  await page.goto('/')
  await expect(cell(page, 'IMG_0008')).toBeVisible()
  await page.getByRole('checkbox', { name: 'Select IMG_0007' }).click()
  await expect(page.getByRole('checkbox', { name: 'Select IMG_0007' })).toHaveAttribute('aria-checked', 'true')
  await page.getByRole('button', { name: 'Open IMG_0003' }).click({ modifiers: ['Shift'] })
  await expect(selected(page)).toHaveCount(5)
  // While something is selected, a click on a picture selects it rather than opening it.
  await page.getByRole('button', { name: 'Open IMG_0001' }).click()
  await expect(selected(page)).toHaveCount(6)
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await page.getByRole('button', { name: 'Open IMG_0001' }).click()
  await expect(selected(page)).toHaveCount(5)
  await bar(page).getByRole('button', { name: 'Clear selection' }).click()
  await expect(selected(page)).toHaveCount(0)
  // With nothing selected, a click opens.
  await page.getByRole('button', { name: 'Open IMG_0001' }).click()
  await expect(page.getByRole('dialog', { name: 'IMG_0001' })).toBeVisible()
})

test('the selection is kept by id through row windowing', async ({ page }) => {
  await mockLibrary(page, library(400))
  await page.goto('/')
  await expect.poll(() => loaded(page)).toBe(400)
  await cell(page, 'IMG_0400').focus()
  await page.keyboard.press('Space')
  // To the last tile of the timeline, far outside the rendered rows, selecting everything on the way.
  await page.keyboard.press('ControlOrMeta+Shift+End')
  await expect(page.getByText('400 selected', { exact: true })).toBeVisible()
  const count = 400
  await expect(cell(page, 'IMG_0001')).toBeFocused()
  await expect(page.locator('[role="gridcell"]:focus')).toHaveAttribute('aria-selected', 'true')
  // Far fewer tiles are in the DOM than are selected; back at the top, the first tile is still selected.
  expect(await grid(page).getByRole('gridcell').count()).toBeLessThan(count)
  await page.keyboard.press('ControlOrMeta+Home')
  await expect(cell(page, 'IMG_0400')).toBeFocused()
  await expect(cell(page, 'IMG_0400')).toHaveAttribute('aria-selected', 'true')
})

test('bulk actions: favorite, add to an album with the picker, and Move to Trash with a confirmation and Undo', async ({ page }) => {
  const m = await mockLibrary(page, library(5))
  m.albums.push({ id: 'al1', name: 'Goa', members: new Set([idOf(1)]) })
  await page.goto('/')
  await expect(cell(page, 'IMG_0005')).toBeVisible()
  await page.getByRole('checkbox', { name: 'Select IMG_0005' }).click()
  await page.getByRole('checkbox', { name: 'Select IMG_0004' }).click({ modifiers: ['Shift'] })
  await expect(bar(page).getByRole('button')).toHaveText(['Favorite', 'Add to album', 'Edit date', 'Set location', 'Tags', 'Download', 'Export', 'Move to Trash', ''])

  await bar(page).getByRole('button', { name: 'Favorite' }).click()
  await expect(bar(page).getByRole('button', { name: 'Unfavorite' })).toBeVisible()
  await expect.poll(() => m.requests.filter((r) => r.method === 'PUT' && r.path.endsWith('/favorite')).map((r) => r.path).sort()).toEqual([
    `/api/assets/${idOf(4)}/favorite`,
    `/api/assets/${idOf(5)}/favorite`,
  ])
  await expect(toast(page)).toContainText('Added 2 photos to favorites')

  await bar(page).getByRole('button', { name: 'Add to album' }).click()
  const picker = page.getByRole('dialog', { name: 'Add 2 photos to an album' })
  await expect(picker.getByRole('button', { name: /Goa/ })).toContainText('1 photo')
  await expectNoSeriousViolations(page)
  await picker.getByRole('button', { name: 'Goa' }).click()
  await expect(toast(page)).toContainText('Added 2 photos to Goa')
  expect([...m.albums[0]!.members].sort()).toEqual([idOf(1), idOf(4), idOf(5)])
  await expect(selected(page)).toHaveCount(0)

  // "New album…" in the picker asks for a name.
  await page.getByRole('checkbox', { name: 'Select IMG_0003' }).click()
  await bar(page).getByRole('button', { name: 'Add to album' }).click()
  await page.getByRole('dialog', { name: 'Add 1 photo to an album' }).getByRole('button', { name: 'New album…' }).click()
  await page.getByLabel('New album name').fill('Lisbon')
  await page.getByRole('button', { name: 'Create album' }).click()
  await expect(toast(page)).toContainText('Added 1 photo to Lisbon')
  expect(m.albums.map((a) => [a.name, a.members.size])).toEqual([
    ['Goa', 3],
    ['Lisbon', 1],
  ])

  await page.getByRole('checkbox', { name: 'Select IMG_0002' }).click()
  await page.getByRole('checkbox', { name: 'Select IMG_0001' }).click()
  await bar(page).getByRole('button', { name: 'Move to Trash' }).click()
  const confirm = page.getByRole('dialog', { name: 'Move 2 photos to Trash?' })
  await expect(confirm).toContainText('They disappear from your library, favorites and albums.')
  await expectNoSeriousViolations(page)
  await confirm.getByRole('button', { name: 'Move to Trash' }).click()
  await expect(toast(page)).toContainText('Moved 2 photos to Trash')
  await expect(page.getByRole('button', { name: /^Open / })).toHaveCount(3)
  expect(m.requests.find((r) => r.path === '/api/assets/trash')!.body).toEqual({ assetIds: [idOf(2), idOf(1)] })
  // Undo takes them out of the trash again; they come back through the change feed.
  await toast(page).getByRole('button', { name: 'Undo' }).click()
  await expect(toast(page)).toContainText('Restored 2 photos')
  expect(m.requests.find((r) => r.path === '/api/assets/restore')!.body).toEqual({ assetIds: [idOf(2), idOf(1)] })
  await expect(page.getByRole('button', { name: /^Open / })).toHaveCount(5)
})

test('download: one photo by its direct link, several as one ZIP through a download link, and a whole album', async ({ page }) => {
  const m = await mockLibrary(page, library(4))
  const sharing = await mockSharing(page, m)
  m.albums.push({ id: 'al1', name: 'Goa', members: new Set([idOf(1), idOf(2)]) })
  await page.goto('/')
  await expect(cell(page, 'IMG_0004')).toBeVisible()

  await page.getByRole('checkbox', { name: 'Select IMG_0004' }).click()
  await bar(page).getByRole('button', { name: 'Download' }).click()
  await expect.poll(() => m.downloads.map((d) => d.id)).toEqual([idOf(4)])
  // One file: no notice, no archive.
  await expect(toast(page)).toHaveCount(0)
  expect(sharing.links).toEqual([])

  await page.getByRole('checkbox', { name: 'Select IMG_0003' }).click()
  await page.getByRole('checkbox', { name: 'Select IMG_0002' }).click()
  await bar(page).getByRole('button', { name: 'Download' }).click()
  await expect(toast(page)).toContainText('Preparing a ZIP of 3 photos.')
  await expect.poll(() => sharing.zips.length).toBe(1)
  expect(sharing.links).toEqual([{ assetIds: [idOf(4), idOf(3), idOf(2)] }])
  // One browser download, not one per file, and the page stayed where it was.
  expect(m.downloads.map((d) => d.id)).toEqual([idOf(4)])
  await expect(page).toHaveURL(/\/$/)

  await nav(page, /Albums/).click()
  await page.getByRole('main').getByRole('link', { name: /Goa/ }).click()
  await page.getByRole('button', { name: 'Download album' }).click()
  await expect.poll(() => sharing.zips.length).toBe(2)
  expect(sharing.links.at(-1)).toEqual({ albumId: 'al1' })
})

test('albums: create, add photos with the picker, cover from the selection and the viewer, remove, rename and delete', async ({ page }) => {
  const m = await mockLibrary(page, library(6))
  await page.goto('/albums')
  await expect(page.getByRole('heading', { level: 1, name: 'Albums' })).toBeVisible()
  await page.getByRole('button', { name: 'New album' }).click()
  await page.getByRole('dialog', { name: 'New album' }).getByLabel('New album name').fill('Porto')
  await page.getByRole('button', { name: 'Create album' }).click()
  await expect(page.getByRole('heading', { level: 1, name: 'Porto' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'This album is empty' })).toBeVisible()
  // The owner can share it (the dialog is covered in sharing.spec.ts).
  await expect(page.getByRole('button', { name: 'Share', exact: true })).toBeVisible()
  await expectNoSeriousViolations(page)

  // Add photos: the library grid in selection mode, where a click selects.
  await page.getByRole('link', { name: 'Add photos' }).click()
  await expect(page.getByRole('heading', { level: 1, name: 'Add photos to Porto' })).toBeVisible()
  await page.getByRole('button', { name: 'Open IMG_0006' }).click()
  await page.getByRole('button', { name: 'Open IMG_0004' }).click({ modifiers: ['Shift'] })
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expectNoSeriousViolations(page)
  await bar(page).getByRole('button', { name: 'Add 3 photos' }).click()
  await expect(page.getByRole('heading', { level: 1, name: 'Porto' })).toBeVisible()
  await expect(toast(page)).toContainText('Added 3 photos to Porto')
  await expect(page.getByRole('button', { name: /^Open / })).toHaveCount(3)

  // Cover from the selection, then from the viewer.
  await page.getByRole('checkbox', { name: 'Select IMG_0004' }).click()
  await bar(page).getByRole('button', { name: 'Use as album cover' }).click()
  await expect(toast(page)).toContainText('Porto has a new cover')
  expect(m.albums[0]!.coverAssetId).toBe(idOf(4))
  await page.getByRole('button', { name: 'Open IMG_0005' }).click()
  const viewer = page.getByRole('dialog', { name: 'IMG_0005' })
  await viewer.getByRole('button', { name: 'Use as album cover' }).click()
  await expect.poll(() => m.albums[0]!.coverAssetId).toBe(idOf(5))
  await viewer.getByRole('button', { name: 'Close photo' }).click()

  await page.getByRole('checkbox', { name: 'Select IMG_0006' }).click()
  await bar(page).getByRole('button', { name: 'Remove from album' }).click()
  await expect(toast(page)).toContainText('Removed 1 photo from Porto')
  await expect(page.getByRole('button', { name: /^Open / })).toHaveCount(2)

  await page.getByRole('button', { name: 'Rename album' }).click()
  await page.getByRole('dialog', { name: 'Rename album' }).getByLabel('Album name').fill('Porto 2024')
  await page.getByRole('button', { name: 'Save' }).click()
  await expect(page.getByRole('heading', { level: 1, name: 'Porto 2024' })).toBeVisible()

  await page.getByRole('button', { name: 'Delete album' }).click()
  const del = page.getByRole('dialog', { name: 'Delete “Porto 2024”?' })
  await expect(del).toContainText('Photos are never deleted')
  await del.getByRole('button', { name: 'Delete album' }).click()
  await expect(page.getByRole('heading', { level: 1, name: 'Albums' })).toBeVisible()
  expect(m.albums).toEqual([])
  // The photos are all still there.
  await nav(page, /Photos/).click()
  await expect(page.getByRole('button', { name: /^Open / })).toHaveCount(6)
})

test('a RAW+JPEG pair is one item: one tile to select, both files in the download', async ({ page }) => {
  const m = await mockLibrary(page, [
    makeRow(1),
    makeRow(2, { pair: { id: 'raw2', fileName: 'IMG_0002.CR3', mime: 'image/x-canon-cr3', isRaw: true, original: 'o' } }),
  ])
  const sharing = await mockSharing(page, m)
  await page.goto('/')
  await expect(page.getByRole('button', { name: /^Open / })).toHaveCount(2)
  await page.keyboard.press('ControlOrMeta+a')
  await expect(page.getByText('2 selected', { exact: true })).toBeVisible()
  await page.getByRole('checkbox', { name: 'Select IMG_0001' }).click()
  await bar(page).getByRole('button', { name: 'Download' }).click()
  // Two files, so one ZIP; the server adds the RAW of the pair it is asked for.
  await expect.poll(() => sharing.zips.length).toBe(1)
  expect(sharing.links).toEqual([{ assetIds: [idOf(2)] }])
  expect(m.downloads).toEqual([])
})

test('the viewer adds to an album and moves to the trash', async ({ page }) => {
  const m = await mockLibrary(page, library(3))
  m.albums.push({ id: 'al1', name: 'Goa', members: new Set() })
  await page.goto('/')
  await page.getByRole('button', { name: 'Open IMG_0002' }).click()
  const viewer = page.getByRole('dialog', { name: 'IMG_0002' })
  await viewer.getByRole('button', { name: 'Add to album' }).click()
  await page.getByRole('dialog', { name: 'Add 1 photo to an album' }).getByRole('button', { name: /Goa/ }).click()
  await expect(toast(page)).toContainText('Added 1 photo to Goa')
  expect([...m.albums[0]!.members]).toEqual([idOf(2)])

  await viewer.getByRole('button', { name: 'Move to Trash' }).click()
  await page.getByRole('dialog', { name: 'Move 1 photo to Trash?' }).getByRole('button', { name: 'Move to Trash' }).click()
  await expect(viewer).toHaveCount(0)
  await expect(page.getByRole('button', { name: /^Open / })).toHaveCount(2)
})

test.describe('phone 375px', () => {
  test.use({ viewport: { width: 375, height: 812 } })

  test('a long press selects; the bar fits with 44px targets', async ({ page }) => {
    await mockLibrary(page, library(4))
    await page.goto('/')
    const open = page.getByRole('button', { name: 'Open IMG_0003' })
    await expect(open).toBeVisible()
    await open.dispatchEvent('pointerdown', { pointerType: 'touch', isPrimary: true, clientX: 50, clientY: 50 })
    await page.waitForTimeout(700)
    await open.dispatchEvent('pointerup', { pointerType: 'touch', isPrimary: true, clientX: 50, clientY: 50 })
    await open.dispatchEvent('click')
    await expect(cell(page, 'IMG_0003')).toHaveAttribute('aria-selected', 'true')
    await expect(page.getByRole('dialog')).toHaveCount(0)

    const buttons = bar(page).getByRole('button')
    for (const b of await buttons.all()) {
      const box = (await b.boundingBox())!
      expect(box.width).toBeGreaterThanOrEqual(44)
      expect(box.height).toBeGreaterThanOrEqual(44)
    }
    const barBox = (await page.locator('.selection-bar').boundingBox())!
    expect(barBox.x + barBox.width).toBeLessThanOrEqual(375)
    // The tab bar is still there to leave the page.
    await expect(page.getByRole('navigation', { name: 'Library tabs' })).toBeVisible()
    await expectNoSeriousViolations(page)
  })
})

test('on a phone the bar keeps Clear in sight, whatever else has to scroll', async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 760 })
  await mockLibrary(page, [makeRow(1), makeRow(2)])
  await page.goto('/')
  await cell(page, 'IMG_0002').getByRole('checkbox').click()
  const clear = bar(page).getByRole('button', { name: 'Clear selection' })
  await expect(clear).toBeInViewport({ ratio: 1 })
  // The library's own actions do not all fit on a narrow phone: the last one is a swipe away, and Clear stays.
  await page.setViewportSize({ width: 360, height: 760 })
  for (const name of ['Favorite', 'Add to album', 'Edit date', 'Set location', 'Tags', 'Download']) await expect(bar(page).getByRole('button', { name })).toBeInViewport({ ratio: 0.95 })
  const trash = bar(page).getByRole('button', { name: 'Move to Trash' })
  await trash.scrollIntoViewIfNeeded()
  await expect(trash).toBeInViewport({ ratio: 0.95 })
  await expect(clear).toBeInViewport({ ratio: 1 })
  await clear.click()
  await expect(clear).toHaveCount(0)
})

test('the bar shows its words only where they all fit, and is never cut off', async ({ page }) => {
  const m = await mockLibrary(page, library(4))
  m.albums.push({ id: 'al1', name: 'Goa', members: new Set([idOf(1), idOf(2)]) })
  await page.goto('/albums/al1')
  await cell(page, 'IMG_0002').getByRole('checkbox').click()
  await expect(bar(page).getByRole('button', { name: 'Export' })).toBeVisible()
  const shown = () =>
    bar(page).evaluate((row) => {
      const labels = [...row.querySelectorAll('.selection-bar__label')].map((el) => el.getBoundingClientRect().width > 1)
      return { fits: row.scrollWidth <= row.clientWidth, words: labels.every(Boolean) ? 'all' : labels.some(Boolean) ? 'some' : 'none' }
    })
  for (const [width, words] of [[650, 'none'], [704, 'none'], [960, 'none'], [1000, 'none'], [1280, 'none'], [1920, 'all'], [720, 'none']] as const) {
    await page.setViewportSize({ width, height: 800 })
    await expect.poll(shown, { message: `at ${width}px` }).toEqual({ fits: true, words })
  }
  // On a phone an album has more actions than fit: an icon cut in half at the edge says that there are more.
  await page.setViewportSize({ width: 360, height: 800 })
  const cut = () =>
    bar(page).evaluate((row) => {
      const edge = row.getBoundingClientRect().right
      return [...row.querySelectorAll('.btn:not(.btn--icon) svg')].some((icon) => {
        const box = icon.getBoundingClientRect()
        return box.left < edge - 5 && box.right > edge + 5
      })
    })
  await expect.poll(cut).toBe(true)
})
