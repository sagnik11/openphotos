import { expect as baseExpect, test, type Page } from '@playwright/test'
import { encodeIndex, decodeIndex, traitsOf } from '../src/timeline/format'
import { entryFromRow } from '../src/timeline/indexStore'
import { LayoutEngine } from '../src/timeline/layout'
import type { AssetRow } from '../src/store/api'
import { expectNoSeriousViolations } from './a11y'
import { loaded, makeRow, mockLibrary, type Row } from './libraryMock'
import { mockMap } from './mapMock'

// The view switcher, the list view and the bento grid (OP-038) against the mocked server: the URL and the memory of
// the view, the photo at the top staying put, selection and the viewer's order shared by all three, the list's
// headers, cells and columns, the bento grid's order and determinism, phones, and axe in each view. 100 000 items are
// timeline.perf.spec.ts.

const expect = baseExpect.configure({ timeout: 15_000 })
test.describe.configure({ timeout: 90_000 })

const DAY = 86_400_000
/** n photos, four a day, newest last (as `makeRow`), in several shapes, with names, sizes and cameras. */
function library(n: number): Row[] {
  return Array.from({ length: n }, (_, i) => {
    const k = i + 1
    const iso = new Date(Date.UTC(2024, 0, 1) + Math.floor(i / 4) * DAY + (i % 4) * 60_000).toISOString().slice(0, 19)
    return makeRow(k, {
      sortKey: `${iso}.${String(k).padStart(6, '0')}`,
      takenAt: { local: iso, tzOffsetMin: 0, source: 'exif' },
      width: [400, 300, 600, 900][k % 4],
      height: [300, 400, 300, 300][k % 4],
      favorite: k % 17 === 0,
      bytes: ((k * 7919) % 500) * 10_000 + 1000,
      ...(k % 2 ? { cameraMake: 'Canon', cameraModel: 'EOS R5' } : {}),
    })
  })
}

const grid = (page: Page) => page.getByRole('grid', { name: 'Photos' })
const view = (page: Page, name: string) => page.getByRole('radiogroup', { name: 'View' }).getByRole('radio', { name })
const param = (page: Page) => new URL(page.url()).searchParams.get('view')
const selectedText = (page: Page) => page.getByText(/^[\d,]+ selected$/)
const shown = (page: Page, style: string) => expect(grid(page)).toHaveAttribute('data-view', style)
const rows = (page: Page) => grid(page).locator('.list-row')

/** The positions of the items on screen below the top bar and the headers, in reading order. */
const onScreen = (page: Page) =>
  page.evaluate(() => {
    const inset = (document.querySelector('.topbar')?.getBoundingClientRect().height ?? 0) + 40
    return [...document.querySelectorAll<HTMLElement>('.timeline [data-index]')]
      .filter((el) => el.getBoundingClientRect().bottom > inset && el.getBoundingClientRect().top < innerHeight)
      .map((el) => Number(el.dataset.index))
      .sort((a, b) => a - b)
  })

async function open(page: Page, n = 400, path = '/') {
  const mock = await mockLibrary(page, library(n))
  await page.goto(path)
  await expect.poll(() => loaded(page)).toBe(n)
  return mock
}

test('the switcher: keyboard, URL, memory per page, Back and reload', async ({ page }) => {
  await open(page)
  await expect(view(page, 'Timeline')).toHaveAttribute('aria-checked', 'true')
  await expect(view(page, 'Map')).not.toHaveAttribute('aria-disabled', 'true')
  await expect(view(page, 'Graph')).toHaveCount(0) // not built (OP-058)
  // The phones' menu does the same and must not show next to the switcher.
  await expect(page.getByRole('button', { name: /^View: / })).toBeHidden()
  await expectNoSeriousViolations(page)

  await view(page, 'Timeline').focus()
  await page.keyboard.press('ArrowRight')
  await shown(page, 'list')
  expect(param(page)).toBe('list')
  await expect(view(page, 'List')).toBeFocused()
  await expectNoSeriousViolations(page)
  await page.keyboard.press('ArrowRight')
  await shown(page, 'bento')
  expect(param(page)).toBe('bento')
  await expectNoSeriousViolations(page)
  // Arrows only move focus to the map (it is a route of its own); the view stays.
  await page.keyboard.press('ArrowRight')
  await expect(view(page, 'Map')).toBeFocused()
  await shown(page, 'bento')

  await page.goBack()
  await shown(page, 'list')
  await page.goBack()
  await shown(page, 'justified')
  expect(param(page)).toBeNull()
  await page.goForward()
  await shown(page, 'list')
  await page.reload()
  await shown(page, 'list')

  // The last view chosen (not one Back or a link showed) is remembered for Photos, not for Favorites.
  await view(page, 'Timeline').click()
  await view(page, 'List').click()
  await page.goto('/')
  await shown(page, 'list')
  await expect.poll(() => param(page)).toBe('list')
  await page.getByRole('link', { name: /^Favorites/ }).first().click()
  await expect(page.getByRole('grid', { name: 'Favorites' })).toHaveAttribute('data-view', 'justified')
  // A link's view wins over the memory.
  await page.goto('/?view=bento')
  await shown(page, 'bento')
})

test('switching keeps the photo at the top, the filter, the sort and the selection', async ({ page }) => {
  await open(page)
  await grid(page).getByRole('checkbox', { name: /^Select IMG_0400/ }).click()
  await page.evaluate(() => window.scrollTo(0, 4000))
  await page.waitForTimeout(400)
  const top = (await onScreen(page))[0]!
  for (const [name, style] of [['List', 'list'], ['Bento', 'bento'], ['Timeline', 'justified'], ['List', 'list']] as const) {
    // (Without scrolling the switcher into view, as a click would.)
    await view(page, name).dispatchEvent('click')
    await shown(page, style)
    await expect.poll(async () => (await onScreen(page)).includes(top), { message: `${name} keeps item ${top}` }).toBe(true)
    await expect(selectedText(page)).toHaveText('1 selected')
  }
  // In the list, where each item has its own row, it is still near the top, below the column headers.
  const y = (await grid(page).locator(`.list-row[data-index="${top}"]`).boundingBox())!.y
  expect(y).toBeGreaterThan(40)
  expect(y).toBeLessThan(360)

  await page.goto('/?view=list&sort=name-asc&type=photo')
  await view(page, 'Bento').click()
  await expect.poll(() => new URL(page.url()).search).toBe('?view=bento&sort=name-asc&type=photo')
})

test('something above the grid that changes height with the view does not lose the photo', async ({ page }) => {
  await open(page)
  await page.addStyleTag({ content: 'main:has(.timeline [data-view=justified]) .filter-bar { padding-block-end: 60px }' })
  await page.evaluate(() => window.scrollTo(0, 4000))
  await page.waitForTimeout(400)
  const top = (await onScreen(page))[0]!
  for (const [name, style] of [['List', 'list'], ['Bento', 'bento'], ['Timeline', 'justified']] as const) {
    await view(page, name).dispatchEvent('click')
    await shown(page, style)
    // Long enough for the browser's own correction of the scroll position, and the grid's look at it.
    await page.waitForTimeout(200)
    expect(await onScreen(page), `${name} keeps item ${top}`).toContain(top)
  }
})

test('list: columns, sorting by header, cells by keyboard, selection and the viewer', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 800 })
  const mock = await open(page, 400, '/?view=list')
  await shown(page, 'list')
  await expect(grid(page)).toHaveAttribute('aria-rowcount', '401')
  const header = (name: string) => grid(page).getByRole('columnheader', { name })
  for (const name of ['Name', 'Date taken', 'Type', 'Size', 'Dimensions', 'Camera']) await expect(header(name)).toBeVisible()
  await expect(header('Date taken')).toHaveAttribute('aria-sort', 'descending')
  // Only the rows near the viewport are in the page, and only their rows were fetched.
  expect(await rows(page).count()).toBeLessThan(80)
  expect(mock.rowRequests.flat().length).toBeLessThan(120)
  const first = rows(page).first()
  await expect(first).toHaveAttribute('aria-rowindex', '2')
  await expect(first).toHaveAccessibleName(/^IMG_0400\.jpg, /)
  await expect(first.getByRole('gridcell').nth(1)).toContainText('IMG_0400.jpg')
  // Small thumbnails only.
  await expect.poll(() => mock.thumbs.length).toBeGreaterThan(0)
  expect(mock.thumbVariants).not.toContain('thumb_m')
  expect(mock.thumbVariants).not.toContain('preview')

  // Cells: one tab stop, arrows, the header above the first row.
  const nameCell = first.getByRole('gridcell').nth(1)
  await nameCell.focus()
  await page.keyboard.press('ArrowDown')
  await expect(rows(page).nth(1).getByRole('gridcell').nth(1)).toBeFocused()
  await page.keyboard.press('ArrowRight')
  await expect(rows(page).nth(1).locator('[data-col="date"]')).toBeFocused()
  await page.keyboard.press('ArrowUp')
  await page.keyboard.press('ArrowUp')
  await expect(header('Date taken')).toBeFocused()
  await expect(grid(page).locator('[tabindex="0"]')).toHaveCount(1)

  // Space selects, Shift extends, Ctrl+A takes everything.
  await page.keyboard.press('ArrowDown')
  await page.keyboard.press('Space')
  await page.keyboard.press('Shift+ArrowDown')
  await page.keyboard.press('Shift+ArrowDown')
  await expect(selectedText(page)).toHaveText('3 selected')
  await expect(first).toHaveAttribute('aria-selected', 'true')
  await page.keyboard.press('Control+a')
  await expect(selectedText(page)).toHaveText('400 selected')
  await page.keyboard.press('Escape')
  await rows(page).nth(1).getByRole('checkbox').click()
  await rows(page).nth(5).locator('[data-col="type"]').click({ modifiers: ['Shift'] })
  await expect(selectedText(page)).toHaveText('5 selected')
  await page.keyboard.press('Escape')

  // Enter opens the viewer; next is the next row.
  await rows(page).nth(2).locator('[data-col="date"]').focus()
  await page.keyboard.press('Enter')
  const viewer = page.getByRole('dialog')
  await expect(viewer).toContainText('IMG_0398')
  await page.keyboard.press('ArrowRight')
  await expect(viewer).toContainText('IMG_0397')
  await page.keyboard.press('Escape')
  await expect(viewer).toBeHidden()

  // Enter on a header sorts, and again reverses.
  await header('Name').focus()
  await page.keyboard.press('Enter')
  await expect(header('Name')).toHaveAttribute('aria-sort', 'ascending')
  expect(new URL(page.url()).searchParams.get('sort')).toBe('name-asc')
  await expect(rows(page).first()).toHaveAccessibleName(/^IMG_0001\.jpg/)
  await header('Name').getByRole('button').click()
  await expect(header('Name')).toHaveAttribute('aria-sort', 'descending')
  await header('Size').getByRole('button').click()
  await expect(header('Size')).toHaveAttribute('aria-sort', 'descending')

  // Alt+arrows resize; the chooser hides a column; a camera in a cell filters.
  const width = async () => (await header('Date taken').boundingBox())!.width
  const before = await width()
  await header('Date taken').focus()
  await page.keyboard.press('Alt+ArrowRight')
  await expect.poll(width).toBeCloseTo(before + 16, 0)
  await page.getByRole('button', { name: 'Columns' }).click()
  await page.getByRole('menuitemcheckbox', { name: 'Type' }).click()
  await expect(header('Type')).toHaveCount(0)
  await page.getByRole('button', { name: 'Columns' }).click()
  await page.getByRole('menuitemcheckbox', { name: 'Compact rows' }).click()
  await expect.poll(async () => (await rows(page).first().boundingBox())!.height).toBe(36)
  await expectNoSeriousViolations(page)
  await grid(page).getByRole('button', { name: 'Canon EOS R5' }).first().click()
  await expect.poll(() => new URL(page.url()).searchParams.get('cam')).toBe('EOS R5')
  await expect(grid(page)).toHaveAttribute('data-count', '200')
  await shown(page, 'list')
})

test('list: live changes show, and a favorite can be set from a row', async ({ page }) => {
  const mock = await open(page, 60, '/?view=list')
  await expect(rows(page).first()).toHaveAccessibleName(/^IMG_0060/)
  await rows(page).first().hover()
  await rows(page).first().getByRole('button', { name: 'Add to favorites' }).click()
  await expect(rows(page).first().getByRole('button', { name: 'Remove from favorites' })).toBeVisible()
  const added = makeRow(61, { sortKey: '2025-01-01T00:00:00.000061', takenAt: { local: '2025-01-01T00:00:00', tzOffsetMin: 0, source: 'exif' } })
  mock.rows.push(added)
  mock.changed.set(added.id, ++mock.seq)
  await expect(rows(page).first()).toHaveAccessibleName(/^IMG_0061/)
})

for (const place of ['the middle', 'the end'] as const) {
  test(`what appears or goes above the grid does not move the photos on screen, at ${place} of the page`, async ({ page }) => {
    await open(page)
    // The count is there before the photos are laid out; until then the page is too short to scroll that far.
    await expect(page.locator('.timeline [role=gridcell][data-id]').first()).toBeVisible()
    await page.evaluate((end) => window.scrollTo(0, end ? document.documentElement.scrollHeight : 4000), place === 'the end')
    expect(await page.evaluate(() => scrollY)).toBeGreaterThanOrEqual(4000)
    await page.waitForTimeout(400)
    const found = await page.waitForFunction(() => {
      const tiles = [...document.querySelectorAll<HTMLElement>('.timeline [role=gridcell][data-id]')]
      return tiles.find((el) => el.getBoundingClientRect().top > innerHeight / 2)?.dataset.id
    })
    const id = await found.jsonValue()
    const tile = page.locator(`[role=gridcell][data-id="${id}"]`)
    const top = () => tile.evaluate((el) => el.getBoundingClientRect().top)
    const before = await top()
    const stays = async (what: string) => {
      // Long enough for a correction that comes late.
      await page.waitForTimeout(300)
      expect(Math.abs((await top()) - before), what).toBeLessThan(2)
    }
    await tile.getByRole('checkbox').dispatchEvent('click')
    await expect(selectedText(page)).toHaveText('1 selected')
    await stays('the selection bar appears')
    await page.keyboard.press('Escape')
    await expect(page.getByRole('toolbar', { name: 'Selection actions' })).toHaveCount(0)
    await stays('the selection bar goes')
    const style = await page.addStyleTag({ content: '.filter-bar { padding-block-end: 60px }' })
    await stays('a line more above the grid')
    await style.evaluate((el) => (el as unknown as Element).remove())
    await stays('and gone again')
  })
}

test('bento: the same arrangement in every engine, in reading order, with month headers', async ({ page }) => {
  const data = library(500)
  const mock = await mockLibrary(page, data)
  await page.goto('/?view=bento')
  await shown(page, 'bento')
  await expect(grid(page)).toHaveAttribute('data-count', '500')
  await expect(grid(page).getByRole('rowheader').first()).toHaveText(/^May 2024 · \d+ items$/)
  await expect(grid(page).locator('.timeline-thumb img').first()).toBeVisible()
  await expect.poll(() => mock.thumbs.length).toBeGreaterThan(0)

  // What this engine shows is what the layout gives in Node for the same items and width.
  const width = await grid(page).evaluate((el) => el.clientWidth)
  const entries = [...data].reverse().map((r) => entryFromRow(r as unknown as AssetRow))
  const columns = decodeIndex(encodeIndex(entries))
  const engine = new LayoutEngine()
  engine.load(columns.keys, columns.aspects, Uint8Array.from(entries, (_, i) => traitsOf(columns.flags[i]!, columns.ids, 16 * i)))
  const layout = engine.setOptions({ width, targetRowHeight: 180, mode: 'month', style: 'bento', gap: 8, headerHeight: 48, groupGap: 16 })
  const tiles = await grid(page).evaluate((el) => {
    const origin = el.getBoundingClientRect()
    return [...el.querySelectorAll<HTMLElement>('[role="gridcell"][data-index]')].map((tile) => {
      const r = tile.getBoundingClientRect()
      return { index: Number(tile.dataset.index), x: r.x - origin.x, y: r.y - origin.y, w: r.width, h: r.height }
    })
  })
  // The newest month (16 photos) and what else is within a screen of the viewport.
  expect(tiles.length).toBeGreaterThanOrEqual(16)
  for (const t of tiles) {
    expect(t.x).toBeCloseTo(layout.tileX[t.index]!, 0)
    expect(t.y).toBeCloseTo(layout.rowTop[layout.tileRow[t.index]!]!, 0)
    expect(t.w).toBeCloseTo(layout.tileWidth[t.index]!, 0)
    expect(t.h).toBeCloseTo(layout.tileHeight[t.index]!, 0)
  }
  // DOM order is the timeline's order and the order on screen: top to bottom, then left to right.
  expect(tiles.map((t) => t.index)).toEqual(tiles.map((_, i) => tiles[0]!.index + i))
  for (let i = 1; i < tiles.length; i++) {
    const [a, b] = [tiles[i - 1]!, tiles[i]!]
    if (Math.abs(a.y - b.y) < 1) expect(b.x).toBeGreaterThan(a.x)
  }

  // Keys, selection and the viewer.
  const cell = (i: number) => grid(page).locator(`[role="gridcell"][data-index="${i}"]`)
  await cell(0).focus()
  await page.keyboard.press('ArrowRight')
  await expect(cell(1)).toBeFocused()
  await page.keyboard.press('Home')
  await expect(cell(0)).toBeFocused()
  await page.keyboard.press('ArrowDown')
  await expect.poll(() => page.evaluate(() => Number((document.activeElement as HTMLElement).dataset.index))).toBeGreaterThan(0)
  await page.keyboard.press('Space')
  await expect(selectedText(page)).toHaveText('1 selected')
  await page.keyboard.press('Escape')
  await cell(0).focus()
  await page.keyboard.press('Enter')
  await expect(page.getByRole('dialog')).toContainText('IMG_0500')
  await page.keyboard.press('ArrowRight')
  await expect(page.getByRole('dialog')).toContainText('IMG_0499')
})

test('phones: a view menu, two-line list rows and two bento columns', async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 800 })
  await open(page, 120)
  await expect(page.getByRole('radiogroup', { name: 'View' })).toBeHidden()
  await page.getByRole('button', { name: 'View: Timeline' }).click()
  await page.getByRole('menuitemradio', { name: 'List' }).click()
  await shown(page, 'list')
  const row = rows(page).first()
  await expect.poll(async () => Math.round((await row.boundingBox())!.height)).toBe(56)
  const name = (await row.locator('.list-name').boundingBox())!
  const date = (await row.locator('[data-col="date"]').boundingBox())!
  expect(date.y).toBeGreaterThanOrEqual(name.y + name.height - 2)
  await expect(row.locator('[data-col="size"]')).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375)
  await expectNoSeriousViolations(page)

  await page.getByRole('button', { name: 'View: List' }).click()
  await page.getByRole('menuitemradio', { name: 'Bento' }).click()
  await shown(page, 'bento')
  const widths = await grid(page).locator('.timeline-tile').evaluateAll((els) => els.map((el) => Math.round(el.getBoundingClientRect().width)))
  const full = await grid(page).evaluate((el) => el.clientWidth)
  for (const w of widths) expect([Math.round((full - 8) / 2), full].some((x) => Math.abs(x - w) <= 1)).toBe(true)
  await expectNoSeriousViolations(page)
})

test('the map: there with the filters, back with them; a long press selects in the list', async ({ page }) => {
  const mock = await mockLibrary(
    page,
    library(40).map((r, i) => ({ ...r, location: { lat: 48 + i / 100, lon: 11 + i / 100 }, hasLocation: true })),
  )
  await mockMap(page, mock)
  await page.goto('/?view=list&type=photo&sort=name-asc')
  await shown(page, 'list')
  await expect.poll(() => loaded(page)).toBe(40)

  // A touch held on a row selects it (the events a long press sends).
  const cell = rows(page).nth(1).locator('[data-col="date"]')
  await cell.dispatchEvent('pointerdown', { pointerType: 'touch', isPrimary: true, button: 0 })
  await expect(selectedText(page)).toHaveText('1 selected')
  await cell.dispatchEvent('pointerup', { pointerType: 'touch', isPrimary: true, button: 0 })
  await page.keyboard.press('Escape')

  await view(page, 'Map').click()
  await expect.poll(() => new URL(page.url()).pathname).toBe('/map')
  expect(new URL(page.url()).searchParams.get('type')).toBe('photo')
  await expect(view(page, 'Map')).toHaveAttribute('aria-checked', 'true')
  await view(page, 'Bento').click()
  await shown(page, 'bento')
  const back = new URL(page.url())
  expect(back.pathname).toBe('/')
  expect([back.searchParams.get('view'), back.searchParams.get('type'), back.searchParams.get('sort')]).toEqual(['bento', 'photo', 'name-asc'])
})

test('the toolbar has two rows at most, and it and the photos share their edges, at every width', async ({ page }) => {
  await open(page, 60)
  for (const width of [360, 480, 600, 650, 720, 800, 959, 960, 1100, 1200, 1280, 1440, 1600]) {
    await page.setViewportSize({ width, height: 900 })
    await expect
      .poll(
        () =>
          page.evaluate(() => {
            const box = (el: Element) => el.getBoundingClientRect()
            const shown = [...document.querySelectorAll('.filter-bar__controls .btn, .filter-bar__controls .segmented')].filter((el) => box(el).width > 0)
            const bar = box(document.querySelector('.filter-bar')!)
            const rows = new Set(shown.map((el) => Math.round((box(el).top + box(el).bottom) / 2)))
            const tiles = [...document.querySelectorAll('.timeline [role=gridcell][data-id]')].map((el) => box(el).right)
            return {
              rows: rows.size <= 2,
              // Whole pixels, and `abs` so that a hair to the left is 0 and not -0.
              left: Math.abs(Math.round(Math.min(...shown.map((el) => box(el).left)) - bar.left)),
              right: Math.abs(Math.round(bar.right - Math.max(...shown.map((el) => box(el).right)))),
              photos: Math.abs(bar.right - Math.max(...tiles)) <= 1.5,
            }
          }),
        { message: `at ${width}px` },
      )
      .toEqual({ rows: true, left: 0, right: 0, photos: true })
  }
})
