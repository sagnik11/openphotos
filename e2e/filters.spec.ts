import { expect as baseExpect, test, type Page, type Locator } from '@playwright/test'
import { expectNoSeriousViolations } from './a11y'
import { idOf, loaded, makeRow, matchesFilter, mockLibrary, type FilterBody, type Row } from './libraryMock'
import { mockSharing } from './sharingMock'

// The filter bar (OP-037) against the mocked server: every facet with live counts, chips and Clear all, the sort
// menu (flat rows for name and size), the URL as the state (reload, back, forward, a bad link), the scroll anchor, the
// selection across filters, the search chip, the mobile sheet, and axe with a popover and the sheet open.

const expect = baseExpect.configure({ timeout: 15_000 })
test.describe.configure({ timeout: 90_000 })

const pad = (n: number, size = 2) => String(n).padStart(size, '0')

/**
 * 48 items over 2023 and 2024 (two a month), in every shape the facets know: videos, RAW files, screenshots, two
 * cameras with their lenses and phones without, with and without a location, three orientations, sizes and uploads.
 */
function library(): Row[] {
  return Array.from({ length: 48 }, (_, i) => {
    const n = i + 1
    const year = n <= 24 ? 2023 : 2024
    const month = Math.floor((n - 1) / 2) % 12 + 1
    const day = n % 2 ? 10 : 20
    const iso = `${year}-${pad(month)}-${pad(day)}T12:00:00`
    const video = n % 8 === 0
    const raw = !video && n % 12 === 5
    const screenshot = !video && !raw && n % 10 === 3
    const camera = screenshot || video ? {} : n % 3 === 0 ? { cameraMake: 'Canon', cameraModel: 'EOS R5', lens: 'RF24-70mm' } : n % 3 === 1 ? { cameraMake: 'Sony', cameraModel: 'A7 IV', lens: 'FE 35mm' } : {}
    const portrait = n % 4 === 1
    const square = n % 7 === 0
    return makeRow(n, {
      fileName: video ? `VID_${pad(n, 4)}.mp4` : raw ? `RAW_${pad(n, 4)}.CR2` : screenshot ? `Screenshot_${pad(n, 4)}.png` : `IMG_${pad(n, 4)}.jpg`,
      kind: video ? 'video' : 'photo',
      mime: video ? 'video/mp4' : raw ? 'image/x-canon-cr2' : screenshot ? 'image/png' : 'image/jpeg',
      isRaw: raw,
      durationMs: video ? 12_000 : null,
      videoStatus: video ? 'ready' : null,
      sortKey: `${iso}.${pad(n, 6)}`,
      takenAt: { local: iso, tzOffsetMin: 0, source: 'exif' },
      // Uploaded in the reverse order of capture: the newest upload is the oldest photo.
      uploadedAt: `2025-01-${pad(Math.floor((48 - n) / 2) + 1)}T08:00:${pad(n % 60)}Z`,
      width: square ? 400 : portrait ? 300 : 400,
      height: square ? 400 : portrait ? 400 : 300,
      bytes: ((n * 7919) % 48) * 100_000 + n,
      hasLocation: n % 2 === 0,
      ...camera,
    })
  })
}

const rows = library()
const count = (body: FilterBody) => rows.filter((r) => matchesFilter(r, body)).length

const toolbar = (page: Page) => page.getByRole('toolbar', { name: 'Filters' })
const facet = (page: Page, name: string) => toolbar(page).getByRole('button', { name: new RegExp(`^${name}`) })
const panel = (page: Page, name: string) => page.getByRole('dialog', { name })
const chips = (page: Page) => page.getByRole('group', { name: 'Active filters' })
const results = (page: Page) => page.locator('.filter-bar__count')
const option = (page: Page, name: string | RegExp) => page.getByRole('checkbox', { name: typeof name === 'string' ? new RegExp(`^${name}\\b`) : name })
const headers = (page: Page) => page.getByRole('grid').getByRole('rowheader')

async function open(page: Page, url = '/') {
  const m = await mockLibrary(page, rows)
  await page.goto(url)
  return m
}

test('each facet narrows the timeline, with live counts, chips and Clear all; the URL follows', async ({ page }) => {
  const m = await open(page)
  await expect.poll(() => loaded(page)).toBe(48)
  await expect(toolbar(page)).toBeVisible()

  // Each facet: open it, pick a value (its count is what selecting it gives), see the chip, remove it.
  const cases: Array<{ facet: string; pick: (page: Page) => Promise<void>; body: FilterBody; chip: string; url: RegExp }> = [
    { facet: 'Type', pick: (p) => option(p, 'Video').check(), body: { kinds: ['video'] }, chip: 'Type: Video', url: /type=video/ },
    { facet: 'Camera', pick: (p) => option(p, 'Canon').check(), body: { cameraMakes: ['Canon'] }, chip: 'Make: Canon', url: /make=Canon/ },
    { facet: 'Lens', pick: (p) => option(p, 'FE 35mm').check(), body: { lenses: ['FE 35mm'] }, chip: 'Lens: FE 35mm', url: /lens=FE\+35mm/ },
    { facet: 'Location', pick: (p) => p.getByRole('radio', { name: /^No location/ }).check(), body: { hasLocation: false }, chip: 'Location: No location', url: /loc=no/ },
    { facet: 'Orientation', pick: (p) => option(p, 'Portrait').check(), body: { orientations: ['portrait'] }, chip: 'Orientation: Portrait', url: /orient=portrait/ },
    { facet: 'File type', pick: (p) => option(p, 'PNG').check(), body: { fileTypes: ['image/png'] }, chip: 'File type: PNG', url: /ft=image%2Fpng/ },
    { facet: 'Date', pick: (p) => option(p, '2023').check(), body: { years: [2023] }, chip: 'Year: 2023', url: /y=2023/ },
  ]
  for (const c of cases) {
    await facet(page, c.facet).click()
    const dialog = panel(page, c.facet)
    await expect(dialog).toBeVisible()
    // Counts are in (the values carry them).
    await expect(dialog.locator('.facet-option__count').first()).toBeVisible()
    await c.pick(page)
    await expect(page).toHaveURL(c.url)
    await expect.poll(() => loaded(page)).toBe(count(c.body))
    await expect(results(page)).toHaveText(`${count(c.body)} results`)
    await expect(facet(page, c.facet)).toHaveAccessibleName(new RegExp(`^${c.facet}\\s+1 selected$`))
    await page.keyboard.press('Escape')
    await expect(dialog).toHaveCount(0)
    await expect(facet(page, c.facet)).toBeFocused()
    await chips(page).getByRole('button', { name: `Remove ${c.chip}` }).click()
    await expect.poll(() => loaded(page)).toBe(48)
  }

  // Facets combine (AND across, OR within); a value that would give nothing is disabled.
  await facet(page, 'Type').click()
  await option(page, 'Video').check()
  await option(page, 'Screenshot').check()
  await expect.poll(() => loaded(page)).toBe(count({ kinds: ['video', 'screenshot'] }))
  await page.keyboard.press('Escape')
  // Videos and screenshots have no camera: no make is listed.
  await facet(page, 'Camera').click()
  await expect(panel(page, 'Camera').getByText('Nothing to choose from yet.').first()).toBeVisible()
  await page.keyboard.press('Escape')
  // The facet requests sent the filter (the counts are for it).
  await expect.poll(() => m.facetRequests.at(-1)).toMatchObject({ kinds: ['video', 'screenshot'] })
  // The other way round: with a Canon chosen, Video would give nothing and is disabled (with its 0).
  await chips(page).getByRole('button', { name: 'Clear all' }).click()
  await facet(page, 'Camera').click()
  await option(page, 'Canon').check()
  await page.keyboard.press('Escape')
  await expect.poll(() => loaded(page)).toBe(count({ cameraMakes: ['Canon'] }))
  await facet(page, 'Type').click()
  await expect(option(page, 'Video')).toBeDisabled()
  await expect(option(page, 'Video')).toHaveAccessibleName(/^Video\s*0$/)
  await expectNoSeriousViolations(page)
  await page.keyboard.press('Escape')

  // The Date facet: a month inside a year, a custom range and On this day.
  await chips(page).getByRole('button', { name: 'Clear all' }).click()
  await expect.poll(() => loaded(page)).toBe(48)
  await expect(chips(page)).toHaveCount(0)
  await facet(page, 'Date').click()
  await panel(page, 'Date').getByRole('button', { name: 'Months of 2024' }).click()
  await panel(page, 'Date').getByRole('group', { name: 'Months of 2024' }).getByRole('checkbox', { name: /^Mar\b/ }).check()
  await expect.poll(() => loaded(page)).toBe(count({ months: ['2024-03'] }))
  await expect(chips(page).getByText('Month: March 2024')).toBeVisible()
  await panel(page, 'Date').getByLabel('From').fill('2024-03-15')
  await expect(page).toHaveURL(/from=2024-03-15/)
  await expect.poll(() => loaded(page)).toBe(count({ months: ['2024-03'], takenFrom: '2024-03-15' }))
  await panel(page, 'Date').getByRole('checkbox', { name: /^On this day/ }).check()
  await expect(page).toHaveURL(/otd=\d\d-\d\d/)
  await expect(chips(page).getByText(/^On this day: /)).toBeVisible()
  await page.keyboard.press('Escape')
  await chips(page).getByRole('button', { name: 'Clear all' }).click()
  await expect.poll(() => loaded(page)).toBe(48)
})

test('the toolbar and its popovers work from the keyboard', async ({ page }) => {
  await open(page)
  await expect.poll(() => loaded(page)).toBe(48)
  await facet(page, 'Date').focus()
  await page.keyboard.press('ArrowRight')
  await expect(facet(page, 'Type')).toBeFocused()
  await page.keyboard.press('End')
  await expect(facet(page, 'File type')).toBeFocused()
  await page.keyboard.press('Home')
  await page.keyboard.press('ArrowRight')
  // ArrowDown opens the popover and focus goes to its first value; Space toggles it.
  await page.keyboard.press('ArrowDown')
  await expect(option(page, 'Photo')).toBeFocused()
  await page.keyboard.press('Space')
  await expect(option(page, 'Photo')).toBeChecked()
  await expect(page).toHaveURL(/type=photo/)
  await expect.poll(() => loaded(page)).toBe(count({ kinds: ['photo'] }))
  await page.keyboard.press('Escape')
  await expect(facet(page, 'Type')).toBeFocused()
  // One tab stop for the toolbar.
  await expect(toolbar(page).locator('[tabindex="0"]')).toHaveCount(1)
})

test('sort: name and size are flat rows without headers; upload date groups by upload day; the URL keeps it', async ({ page }) => {
  await open(page)
  await expect.poll(() => loaded(page)).toBe(48)
  await expect(headers(page).first()).toBeVisible()
  await expect(page.getByRole('radiogroup', { name: 'Group by' })).toBeVisible()

  await page.getByRole('button', { name: /^Sort: / }).click()
  await page.getByRole('menuitemradio', { name: 'Name, A to Z' }).click()
  await expect(page).toHaveURL(/sort=name-asc/)
  await expect(headers(page)).toHaveCount(0)
  await expect(page.getByRole('radiogroup', { name: 'Group by' })).toHaveCount(0)
  // No scrubber without dates.
  await expect(page.getByRole('slider', { name: 'Jump to date' })).toHaveCount(0)
  const first = page.locator('[role="gridcell"][data-index="0"]')
  await expect(first).toHaveAttribute('aria-label', /^IMG_0001 /)
  await expectNoSeriousViolations(page)

  // Reload keeps it.
  await page.reload()
  await expect(first).toHaveAttribute('aria-label', /^IMG_0001 /)
  await page.getByRole('button', { name: 'Sort: Name, A to Z' }).click()
  await expect(page.getByRole('menuitemradio', { name: 'Name, A to Z' })).toHaveAttribute('aria-checked', 'true')
  await page.getByRole('menuitemradio', { name: 'Size, largest first' }).click()
  const largest = [...rows].sort((a, b) => Number(b.bytes) - Number(a.bytes))[0]!
  await expect(first).toHaveAttribute('aria-label', new RegExp(`^${largest.fileName.replace(/\.\w+$/, '')} `))

  // Back steps through the sorts; forward again.
  await page.goBack()
  await expect(page).toHaveURL(/sort=name-asc/)
  await expect(first).toHaveAttribute('aria-label', /^IMG_0001 /)
  await page.goBack()
  await expect(page).not.toHaveURL(/sort=/)
  await expect(headers(page).first()).toBeVisible()
  await page.goForward()
  await expect(page).toHaveURL(/sort=name-asc/)

  // Upload date: headers are upload days.
  await page.getByRole('button', { name: /^Sort: / }).click()
  await page.getByRole('menuitemradio', { name: 'Date uploaded, newest first' }).click()
  await expect(headers(page).first()).toHaveText(/^Uploaded /)
  // Oldest taken first: the oldest photo leads.
  await page.getByRole('button', { name: /^Sort: / }).click()
  await page.getByRole('menuitemradio', { name: 'Date taken, oldest first' }).click()
  await expect(headers(page).first()).toHaveText(/2023/)
})

test('a link restores the filters and the order; a bad value is dropped and reported', async ({ page }) => {
  await open(page, '/?type=photo&y=2024&cam=EOS%20R5&sort=taken-asc')
  const body: FilterBody = { kinds: ['photo'], years: [2024], cameraModels: ['EOS R5'] }
  await expect.poll(() => loaded(page)).toBe(count(body))
  await expect(chips(page).getByText('Type: Photo')).toBeVisible()
  await expect(chips(page).getByText('Year: 2024')).toBeVisible()
  await expect(chips(page).getByText('Camera: EOS R5')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Sort: Date taken, oldest first' })).toBeVisible()
  await facet(page, 'Type').click()
  await expect(option(page, 'Photo')).toBeChecked()
  await page.keyboard.press('Escape')

  await page.goto('/?type=bogus,video&y=2024&sort=sideways')
  await expect(page.locator('.toast')).toContainText('Some filters in this link were not recognized.')
  await expect(page).toHaveURL(/\?y=2024&type=video$/)
  await expect.poll(() => loaded(page)).toBe(count({ kinds: ['video'], years: [2024] }))
})

test('a filter keeps the photo at the top when it stays, else starts at the top; the selection is kept by id', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 600 })
  await open(page)
  await expect.poll(() => loaded(page)).toBe(48)

  // Select a video and a photo, then show only videos: the photo is hidden, still selected.
  await page.getByRole('checkbox', { name: 'Select VID_0048' }).click()
  await page.getByRole('checkbox', { name: 'Select IMG_0047' }).click()
  await expect(page.locator('.selection-bar__count')).toHaveText('2 selected')
  await facet(page, 'Type').click()
  await option(page, 'Video').check()
  await page.keyboard.press('Escape')
  await expect.poll(() => loaded(page)).toBe(count({ kinds: ['video'] }))
  await expect(page.locator('.selection-bar__count')).toHaveText('1 selected')
  await expect(page.getByText('1 selected item is hidden by the filters.')).toBeVisible()
  await chips(page).getByRole('button', { name: 'Remove Type: Video' }).click()
  await expect(page.locator('.selection-bar__count')).toHaveText('2 selected')
  await expect(page.getByText(/hidden by the filters/)).toHaveCount(0)
  await page.keyboard.press('Escape')

  // The scroll anchor across filter changes (here by Back and Forward, which change the filter wherever the page is
  // scrolled). Filter to 2024, then back to everything.
  await facet(page, 'Date').click()
  await option(page, '2024').check()
  await page.keyboard.press('Escape')
  await expect.poll(() => loaded(page)).toBe(count({ years: [2024] }))
  await page.goBack()
  await expect.poll(() => loaded(page)).toBe(48)
  // Down to a 2024 photo (the newer half is the top half): Forward to 2024 keeps it where it is on screen.
  await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight * 0.2))
  await page.waitForTimeout(400)
  const kept = await anchorTile(page)
  expect(rows.find((r) => r.id === kept.id)!.sortKey.startsWith('2024')).toBe(true)
  await page.goForward()
  await expect.poll(() => loaded(page)).toBe(count({ years: [2024] }))
  const tile = page.locator(`[role="gridcell"][data-id="${kept.id}"]`)
  await expect.poll(async () => Math.abs((await tile.evaluate((el) => el.getBoundingClientRect().top)) - kept.top)).toBeLessThan(8)
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBeGreaterThan(100)

  // Back to everything, down to a 2023 photo: Forward to 2024 does not have it, so the list starts at its top.
  await page.goBack()
  await expect.poll(() => loaded(page)).toBe(48)
  await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight * 0.85))
  await page.waitForTimeout(400)
  const dropped = await anchorTile(page)
  expect(rows.find((r) => r.id === dropped.id)!.sortKey.startsWith('2023')).toBe(true)
  await page.goForward()
  await expect.poll(() => loaded(page)).toBe(count({ years: [2024] }))
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBeLessThan(10)
})

/** The first tile in reading order whose row shows below the top bar and the group header. */
async function anchorTile(page: Page): Promise<{ id: string; top: number }> {
  let found: { id: string; top: number } | null = null
  await expect
    .poll(async () => {
      found = await page.evaluate(() => {
        const inset = (document.querySelector('.topbar')?.getBoundingClientRect().height ?? 0) + 48
        let best: { index: number; id: string; top: number } | null = null
        for (const el of document.querySelectorAll<HTMLElement>('[role="gridcell"][data-index]')) {
          const r = el.getBoundingClientRect()
          if (r.bottom <= inset || r.top >= innerHeight) continue
          const index = Number(el.dataset.index)
          if (!best || index < best.index) best = { index, id: el.dataset.id!, top: r.top }
        }
        return best && { id: best.id, top: best.top }
      })
      return found
    })
    .toBeTruthy()
  return found!
}

test('the search text is a chip too', async ({ page }) => {
  await open(page)
  await expect.poll(() => loaded(page)).toBe(48)
  await page.getByRole('textbox', { name: 'Search photos' }).fill('VID')
  await expect.poll(() => loaded(page)).toBe(rows.filter((r) => r.fileName.includes('VID')).length)
  await expect(chips(page).getByText('Search: VID')).toBeVisible()
  await chips(page).getByRole('button', { name: 'Remove Search: VID' }).click()
  await expect(page.getByRole('textbox', { name: 'Search photos' })).toHaveValue('')
  await expect.poll(() => loaded(page)).toBe(48)
})

test('Favorites and albums have the bar; a shared album offers Added by', async ({ page }) => {
  const people = [
    { id: '11111111-1111-4111-8111-111111111111', name: 'Olive Owner' },
    { id: '22222222-2222-4222-8222-222222222222', name: 'Ana Lima' },
  ]
  const m = await mockLibrary(page, rows.map((r, i) => ({ ...r, favorite: i % 3 === 0 })))
  m.albums.push({ id: 'al1', name: 'Trip', members: new Set(rows.slice(0, 10).map((r) => r.id)) })
  const sharing = await mockSharing(page, m)
  const shared = Array.from({ length: 6 }, (_, i) =>
    makeRow(100 + i, { id: idOf(100 + i, 'o'), fileName: `SHARED_${i}.jpg`, mine: false, ownerName: people[i % 2]!.name, uploadedBy: people[i % 2] }),
  )
  sharing.sharedWithMe.push({ id: 'sh1', name: 'Wedding', ownerName: 'Olive Owner', role: 'contributor', rows: shared })

  await page.goto('/favorites')
  await expect.poll(() => loaded(page)).toBe(16)
  await facet(page, 'Type').click()
  await option(page, 'Video').check()
  await expect.poll(() => loaded(page)).toBe(rows.filter((r, i) => i % 3 === 0 && r.kind === 'video').length)
  await page.keyboard.press('Escape')
  await expect.poll(() => m.facetRequests.at(-1)).toMatchObject({ favorite: true, kinds: ['video'] })

  await page.goto('/albums/al1?orient=portrait')
  await expect.poll(() => loaded(page)).toBe(rows.slice(0, 10).filter((r) => matchesFilter(r, { orientations: ['portrait'] })).length)
  await expect(facet(page, 'Added by')).toHaveCount(0)

  await page.goto('/shared/sh1')
  await expect.poll(() => loaded(page)).toBe(6)
  await facet(page, 'Added by').click()
  await option(page, 'Ana Lima').check()
  await expect(page).toHaveURL(new RegExp(`by=${people[1]!.id}`))
  await expect.poll(() => loaded(page)).toBe(3)
  await expect(chips(page).getByText('Added by: Ana Lima')).toBeVisible()
})

/** Opens the library with the counts kept back until the returned function is called. */
async function openWithoutCounts(page: Page, url = '/') {
  await mockLibrary(page, rows)
  let release!: () => void
  const held = new Promise<void>((resolve) => (release = resolve))
  // After the mock's own route, so that it is asked first.
  await page.route('**/api/facets', async (route) => {
    await held
    await route.fallback()
  })
  await page.goto(url)
  return release
}

/** A press on `target` during which the counts arrive. Returns how far the target moved while the pointer was down. */
async function pressWhileCountsArrive(page: Page, target: Locator, release: () => void) {
  await target.scrollIntoViewIfNeeded()
  const before = (await target.boundingBox())!
  await page.mouse.move(before.x + before.width / 2, before.y + before.height / 2)
  await page.mouse.down()
  const answered = page.waitForResponse('**/api/facets')
  release()
  await (await answered).finished()
  // Time for the page to move the target, which it must not: there is nothing to wait for.
  await page.waitForTimeout(250)
  const during = (await target.boundingBox())!
  await page.mouse.up()
  return Math.abs(during.y - before.y)
}

test('a date is not moved from under the pointer by the years arriving', async ({ page }) => {
  const release = await openWithoutCounts(page)
  await expect.poll(() => loaded(page)).toBe(48)
  await facet(page, 'Date').click()
  const box = option(page, 'On this day')
  expect(await pressWhileCountsArrive(page, box, release)).toBeLessThan(1)
  await expect(box).toBeChecked()
  await expect(page).toHaveURL(/otd=/)
  await expect(option(page, '2024')).toBeVisible()
})

test.describe('on a phone', () => {
  test.use({ viewport: { width: 375, height: 812 } })

  test('a box does not move when the counts arrive, and the tap on it counts', async ({ page }) => {
    const release = await openWithoutCounts(page)
    await expect.poll(() => loaded(page)).toBe(48)
    await page.getByRole('button', { name: 'Filters', exact: true }).click()
    const sheet = page.getByRole('dialog', { name: 'Filters' })
    const video = sheet.getByRole('checkbox', { name: /^Video\b/ })
    expect(await pressWhileCountsArrive(page, video, release)).toBeLessThan(1)
    await expect(video).toBeChecked()
    await expect(page).toHaveURL(/type=video/)
  })

  test('a tap counts on a chosen value that the arriving counts would move', async ({ page }) => {
    const release = await openWithoutCounts(page, '/?make=Canon')
    await expect.poll(() => loaded(page)).toBe(count({ cameraMakes: ['Canon'] }))
    await page.getByRole('button', { name: 'Filters (1)' }).click()
    const sheet = page.getByRole('dialog', { name: 'Filters' })
    // A chosen value is listed before the counts are in; the years then arrive above it.
    const canon = sheet.getByRole('checkbox', { name: /^Canon\b/ })
    expect(await pressWhileCountsArrive(page, canon, release)).toBeLessThan(1)
    await expect(page).not.toHaveURL(/make=/)
    await expect.poll(() => loaded(page)).toBe(48)
  })

  test('the facets collapse into a Filters button that opens a bottom sheet', async ({ page }) => {
    await open(page)
    await expect.poll(() => loaded(page)).toBe(48)
    await expect(toolbar(page)).toBeHidden()
    const button = page.getByRole('button', { name: 'Filters', exact: true })
    await button.click()
    const sheet = page.getByRole('dialog', { name: 'Filters' })
    await expect(sheet).toBeVisible()
    await sheet.getByRole('checkbox', { name: /^Video\b/ }).check()
    await expect(page).toHaveURL(/type=video/)
    const n = count({ kinds: ['video'] })
    await expect(sheet.getByRole('button', { name: `Show ${n} results` })).toBeVisible()
    // Every value in the sheet is a 44 px target.
    for (const target of await sheet.locator('.facet-option').all()) {
      if (!(await target.isVisible())) continue
      // Rounded: Firefox reports 43.99998 for a row that starts between two pixels.
      expect(Math.round((await target.boundingBox())!.height)).toBeGreaterThanOrEqual(44)
    }
    await sheet.getByRole('radio', { name: 'Size, largest first' }).check()
    await expect(page).toHaveURL(/sort=size-desc/)
    await expectNoSeriousViolations(page)
    await sheet.getByRole('button', { name: `Show ${n} results` }).click()
    await expect(sheet).toBeHidden()
    await expect(page.getByRole('button', { name: 'Filters (1)' })).toBeVisible()
    await expect.poll(() => loaded(page)).toBe(n)
    await expect(chips(page).getByText('Type: Video')).toBeVisible()
    await expectNoSeriousViolations(page)
  })
})
