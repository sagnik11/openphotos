import { expect as baseExpect, test, type Page } from '@playwright/test'
import { expectNoSeriousViolations } from './a11y'
import { idOf, loaded, makeRow, mockLibrary, type Row } from './libraryMock'

// The timeline (OP-035) against the mocked server: day, month and year groups, the group switch, "Select day" over
// items whose rows are not loaded, the scrubber, the viewer across the whole timeline, and live inserts that do not
// move what is on screen. Scrolling 100 000 items is timeline.perf.spec.ts.

const expect = baseExpect.configure({ timeout: 15_000 })
test.describe.configure({ timeout: 90_000 })

const DAY = 86_400_000
/** n photos, `perDay` a day (every `every` days) from `start` on (newest last, as `makeRow`), in three shapes. */
function dated(n: number, perDay: number, over: (k: number) => Partial<Row> = () => ({}), { start = Date.UTC(2024, 0, 1), every = 1 } = {}): Row[] {
  return Array.from({ length: n }, (_, i) => {
    const k = i + 1
    const iso = new Date(start + Math.floor(i / perDay) * every * DAY + (i % perDay) * 60_000).toISOString().slice(0, 19)
    return makeRow(k, {
      sortKey: `${iso}.${String(k).padStart(6, '0')}`,
      takenAt: { local: iso, tzOffsetMin: 0, source: 'exif' },
      width: [400, 300, 600][k % 3],
      height: [300, 400, 300][k % 3],
      ...over(k),
    })
  })
}

const dayLabel = (iso: string) =>
  new Intl.DateTimeFormat('en-US', { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' }).format(new Date(`${iso}T00:00:00Z`))

const grid = (page: Page) => page.getByRole('grid')
const radio = (page: Page, name: string) => page.getByRole('radiogroup', { name: 'Group by' }).getByRole('radio', { name })
const selectedText = (page: Page) => page.getByText(/^[\d,]+ selected$/)

/** The tile the timeline anchors on: the first in reading order whose row shows below the top bar and header. */
async function anchorTile(page: Page) {
  let found: { index: number; top: number } | null = null
  // (Polled: right after a scroll the rows there may not be rendered yet.)
  await expect.poll(async () => (found = await anchorNow(page))).toBeTruthy()
  return found!
}
const anchorNow = (page: Page) =>
  page.evaluate(() => {
    const inset = (document.querySelector('.topbar')?.getBoundingClientRect().height ?? 0) + 48
    let best: { index: number; top: number } | null = null
    for (const el of document.querySelectorAll<HTMLElement>('[role="gridcell"][data-index]')) {
      const r = el.getBoundingClientRect()
      if (r.bottom <= inset || r.top >= innerHeight) continue
      const index = Number(el.dataset.index)
      if (!best || index < best.index) best = { index, top: r.top }
    }
    return best
  })
const topOf = (page: Page, index: number) =>
  page.locator(`[role="gridcell"][data-index="${index}"]`).evaluate((el) => el.getBoundingClientRect().top)

test('day, month and year groups; the switch keeps the first visible photo in place and is remembered per page', async ({ page }) => {
  // 150 days of 4 photos: 1 January to 29 May 2024.
  await mockLibrary(page, dated(600, 4, (k) => ({ favorite: k % 10 === 0 })))
  await page.goto('/')
  await expect.poll(() => loaded(page)).toBe(600)
  const headers = grid(page).getByRole('rowheader')
  await expect(headers.first()).toHaveText(dayLabel('2024-05-29'))
  await expect(radio(page, 'Day')).toHaveAttribute('aria-checked', 'true')
  // A group is a row group named by its date, with a header row: the date and "Select day".
  await expect(grid(page).getByRole('rowgroup', { name: dayLabel('2024-05-29') })).toBeVisible()
  await expect(page.getByRole('checkbox', { name: `Select day, ${dayLabel('2024-05-29')}` })).toHaveAttribute('aria-checked', 'false')
  await expectNoSeriousViolations(page)

  // Down the timeline, switch to months: the photo at the top stays where it was.
  await page.evaluate(() => window.scrollTo(0, 6000))
  await page.waitForTimeout(300)
  const before = await anchorTile(page)
  // (Without scrolling the switch into view, as a click would.)
  await radio(page, 'Month').dispatchEvent('click')
  await expect(headers.first()).toHaveText(/^\w+ 2024/)
  await expect(page.locator(`[role="gridcell"][data-index="${before.index}"]`)).toBeVisible()
  await expect.poll(() => topOf(page, before.index)).toBeCloseTo(before.top, -1)
  // Month headers say how many photos; months have "Select month".
  await expect(grid(page).getByRole('rowheader', { name: /^May 2024 · 116 items$/ })).toHaveCount(1)
  // So does a narrower window.
  const wide = await anchorTile(page)
  await page.setViewportSize({ width: 900, height: 720 })
  await expect(page.locator(`[role="gridcell"][data-index="${wide.index}"]`)).toBeVisible()
  // (Within a few pixels: the page header above the grid may wrap differently.)
  await expect.poll(async () => Math.abs((await topOf(page, wide.index)) - wide.top)).toBeLessThan(24)
  await page.setViewportSize({ width: 1280, height: 720 })
  await page.evaluate(() => window.scrollTo(0, 0))
  await expect(page.getByRole('checkbox', { name: /^Select month, May 2024/ })).toBeVisible()

  // Years: one group, no select box.
  await radio(page, 'Year').click()
  await expect(headers).toHaveCount(1)
  await expect(headers.first()).toHaveText('2024 · 600 items')
  await expect(page.getByRole('checkbox', { name: /^Select (day|month)/ })).toHaveCount(0)
  await expectNoSeriousViolations(page)

  // Remembered for Photos; Favorites has its own (days, the default).
  await radio(page, 'Month').click()
  await page.reload()
  await expect(radio(page, 'Month')).toHaveAttribute('aria-checked', 'true')
  await page.getByRole('navigation', { name: 'Library', exact: true }).getByRole('link', { name: /Favorites/ }).click()
  await expect.poll(() => loaded(page)).toBe(60)
  await expect(radio(page, 'Day')).toHaveAttribute('aria-checked', 'true')
})

test('Select day selects every photo of the day, also those whose rows are not loaded; Ctrl+A the whole timeline', async ({ page }) => {
  // Two days of 300 photos: a day is many screens tall.
  const m = await mockLibrary(page, dated(600, 300))
  await page.goto('/')
  await expect.poll(() => loaded(page)).toBe(600)
  const newest = dayLabel('2024-01-02')
  const day = page.getByRole('checkbox', { name: `Select day, ${newest}` })
  await day.click()
  await expect(selectedText(page)).toHaveText('300 selected')
  await expect(day).toHaveAttribute('aria-checked', 'true')
  // Only the rows near the viewport were fetched.
  expect(new Set(m.rowRequests.flat()).size).toBeLessThan(200)
  // One photo less: the day is partly selected.
  await page.getByRole('checkbox', { name: 'Select IMG_0600' }).click()
  await expect(selectedText(page)).toHaveText('299 selected')
  await expect(day).toHaveAttribute('aria-checked', 'mixed')
  await day.click()
  await expect(selectedText(page)).toHaveText('300 selected')
  await day.click()
  await expect(selectedText(page)).toHaveCount(0)

  // Ctrl+A over the whole index, then Trash: every id goes to the server, loaded or not.
  await page.getByRole('checkbox', { name: 'Select IMG_0599' }).click()
  await page.keyboard.press('ControlOrMeta+a')
  await expect(selectedText(page)).toHaveText('600 selected')
  await page.getByRole('toolbar', { name: 'Selection actions' }).getByRole('button', { name: 'Move to Trash' }).click()
  await page.getByRole('dialog', { name: 'Move 600 photos to Trash?' }).getByRole('button', { name: 'Move to Trash' }).click()
  await expect(page.locator('.toast')).toContainText('Moved 600 photos to Trash')
  const trashed = m.requests.filter((r) => r.path === '/api/assets/trash').flatMap((r) => (r.body as { assetIds: string[] }).assetIds)
  expect(new Set(trashed).size).toBe(600)
  await expect(grid(page)).toHaveCount(0)
})

test('the scrubber: a slider over the months, with keys, clicks and a date while dragging', async ({ page }) => {
  // Three years, a photo every other day: January 2022 to December 2024.
  await mockLibrary(page, dated(540, 1, undefined, { start: Date.UTC(2022, 0, 1), every: 2 }))
  await page.goto('/')
  await expect.poll(() => loaded(page)).toBe(540)
  const slider = page.getByRole('slider', { name: 'Jump to date' })
  await expect(slider).toHaveAttribute('aria-orientation', 'vertical')
  const newest = await slider.getAttribute('aria-valuetext')
  expect(newest).toMatch(/^\w+ 2024$/)
  await expectNoSeriousViolations(page)

  // End: the oldest month, at the top of the screen; Home: back to the newest.
  await slider.focus()
  await page.keyboard.press('End')
  await expect(slider).toHaveAttribute('aria-valuetext', /^\w+ 2022$/)
  await expect.poll(() => page.evaluate(() => scrollY)).toBeGreaterThan(5000)
  await page.keyboard.press('Home')
  await expect(slider).toHaveAttribute('aria-valuetext', newest!)
  await expect.poll(() => page.evaluate(() => scrollY)).toBeLessThan(400)
  // PageDown: a year older.
  await page.keyboard.press('PageDown')
  await expect(slider).toHaveAttribute('aria-valuetext', /^\w+ 2023$/)

  // A click halfway down jumps there; dragging shows the month under the pointer.
  const box = (await slider.boundingBox())!
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2)
  await page.mouse.down()
  await expect(page.locator('.scrubber__bubble')).toHaveText(/^\w{3} 202\d$/)
  await page.mouse.move(box.x + box.width / 2, box.y + box.height * 0.95, { steps: 4 })
  await expect(page.locator('.scrubber__bubble')).toHaveText(/ 2022$/)
  await page.mouse.up()
  await expect(slider).toHaveAttribute('aria-valuetext', /^\w+ 2022$/)
  // The tiles where it landed are there.
  await expect(grid(page).getByRole('rowheader').first()).toBeVisible()
})

test('the viewer steps across the whole timeline, fetching rows it does not have', async ({ page }) => {
  const m = await mockLibrary(page, dated(500, 250))
  await page.goto('/')
  await expect.poll(() => loaded(page)).toBe(500)
  await page.getByRole('button', { name: 'Open IMG_0500' }).click()
  const viewer = page.getByRole('dialog', { name: 'IMG_0500' })
  await expect(viewer).toBeVisible()
  // End: the oldest photo, far below anything loaded.
  expect(m.rowRequests.flat()).not.toContain(idOf(1))
  await page.keyboard.press('End')
  await expect(page.getByRole('dialog', { name: 'IMG_0001' })).toBeVisible()
  await page.keyboard.press('ArrowLeft')
  await expect(page.getByRole('dialog', { name: 'IMG_0002' })).toBeVisible()
  await page.keyboard.press('ArrowRight')
  await expect(page.getByRole('dialog', { name: 'IMG_0001' })).toBeVisible()
  // A deep link to a photo in the middle opens it, and stepping on from it works.
  await page.goto(`/?open=${idOf(250)}`)
  await expect(page.getByRole('dialog', { name: 'IMG_0250' })).toBeVisible()
  // (Once the index is in, the viewer knows its neighbours.)
  await expect(page.getByRole('button', { name: 'Next photo' })).toHaveAttribute('aria-disabled', 'false')
  await page.keyboard.press('ArrowRight')
  await expect(page.getByRole('dialog', { name: 'IMG_0249' })).toBeVisible()
})

test('a live insert above the viewport does not move what is on screen; a removal neither', async ({ page }) => {
  const m = await mockLibrary(page, dated(400, 5))
  await page.goto('/')
  await expect.poll(() => loaded(page)).toBe(400)
  await page.evaluate(() => window.scrollTo(0, 5000))
  await page.waitForTimeout(300)
  const before = await anchorTile(page)
  // (Its name, once its row is in.)
  const tile = page.locator(`[role="gridcell"][data-index="${before.index}"]`)
  await expect(tile).toHaveAttribute('aria-label', /^IMG_/)
  const id = await tile.getAttribute('aria-label')

  // Another device uploads a newer photo: it goes in at the top, above the viewport.
  const fresh = makeRow(5000, { fileName: 'Fresh.jpg', sortKey: '2025-01-01T10:00:00.005000', takenAt: { local: '2025-01-01T10:00:00', tzOffsetMin: 0, source: 'exif' } })
  m.rows.push(fresh)
  m.changed.set(fresh.id, ++m.seq)
  await expect.poll(() => loaded(page)).toBe(401)
  const after = page.locator(`[role="gridcell"][data-index="${before.index + 1}"]`)
  await expect(after).toHaveAttribute('aria-label', id!)
  await expect.poll(() => after.evaluate((el) => el.getBoundingClientRect().top)).toBeCloseTo(before.top, 0)

  // And it is deleted again elsewhere.
  m.rows.splice(m.rows.indexOf(fresh), 1)
  m.changed.set(fresh.id, ++m.seq)
  await expect.poll(() => loaded(page)).toBe(400)
  const back = page.locator(`[role="gridcell"][data-index="${before.index}"]`)
  await expect(back).toHaveAttribute('aria-label', id!)
  await expect.poll(() => back.evaluate((el) => el.getBoundingClientRect().top)).toBeCloseTo(before.top, 0)
})
