import { expect as baseExpect, test, type Page } from '@playwright/test'
import { expectNoSeriousViolations } from './a11y'
import { library, makeRow, mockLibrary, type Row } from './libraryMock'

// Correcting dates (OP-042) against the mocked server: the dialog from the selection bar and from the viewer, its
// live preview and validation, and the timeline moving the photos without moving what the user is looking at.

const expect = baseExpect.configure({ timeout: 15_000 })
test.describe.configure({ timeout: 90_000 })

const DAY = 86_400_000
/** n photos, four a day from 1 January 2024 (newest last, as `makeRow`). */
function dated(n: number): Row[] {
  return Array.from({ length: n }, (_, i) => {
    const k = i + 1
    const iso = new Date(Date.UTC(2024, 0, 1) + Math.floor(i / 4) * DAY + (i % 4) * 60_000).toISOString().slice(0, 19)
    return makeRow(k, { sortKey: `${iso}.${String(k).padStart(6, '0')}`, takenAt: { local: iso, tzOffsetMin: 0, source: 'exif' } })
  })
}

const grid = (page: Page) => page.getByRole('grid')
const cell = (page: Page, name: string) => grid(page).getByRole('gridcell', { name: new RegExp(`^${name} `) })
const bar = (page: Page) => page.getByRole('toolbar', { name: 'Selection actions' })
const toast = (page: Page) => page.locator('.toast')

/** The first tile in reading order below the top bar: what the timeline anchors on. */
const anchorNow = (page: Page) =>
  page.evaluate(() => {
    const inset = (document.querySelector('.topbar')?.getBoundingClientRect().height ?? 0) + 48
    let best: { index: number; top: number; id: string } | null = null
    for (const el of document.querySelectorAll<HTMLElement>('[role="gridcell"][data-index]')) {
      const r = el.getBoundingClientRect()
      if (r.bottom <= inset || r.top >= innerHeight) continue
      const index = Number(el.dataset.index)
      if (!best || index < best.index) best = { index, top: r.top, id: el.dataset.id ?? '' }
    }
    return best
  })

/** The grid is there before its photos are laid out; until then the page is too short to scroll that far. */
async function scrollDown(page: Page) {
  await expect(grid(page).locator('[role="gridcell"][data-index]').first()).toBeVisible()
  await page.evaluate(() => window.scrollTo(0, 4000))
  expect(await page.evaluate(() => scrollY)).toBe(4000)
}

test('a bulk edit moves the photos to their new place and keeps the scroll anchor', async ({ page }) => {
  const m = await mockLibrary(page, dated(400))
  await page.goto('/')
  await scrollDown(page)
  await expect.poll(() => anchorNow(page)).toBeTruthy()
  const before = (await anchorNow(page))!

  // Two photos from the lower part of the screen (further along than the anchor), selected with their checkboxes.
  const ids = await page.evaluate(() => {
    const out: Array<{ index: number; id: string }> = []
    for (const el of document.querySelectorAll<HTMLElement>('[role="gridcell"][data-index]')) {
      const r = el.getBoundingClientRect()
      if (r.top > 0 && r.bottom < innerHeight) out.push({ index: Number(el.dataset.index), id: el.dataset.id ?? '' })
    }
    return out.sort((x, y) => x.index - y.index).map((v) => v.id)
  })
  const moved = ids.slice(-2)
  for (const id of moved) await page.locator(`[role="gridcell"][data-id="${id}"]`).getByRole('checkbox').click()
  await bar(page).getByRole('button', { name: 'Edit date' }).click()

  const dialog = page.getByRole('dialog', { name: 'Edit date and time of 2 photos' })
  await expect(dialog).toBeVisible()
  await dialog.getByLabel('Date and time', { exact: true }).fill('2030-05-06T07:08:09')
  await expect(dialog.getByTestId('date-preview')).toContainText('2 photos:')
  await expect(dialog.getByTestId('date-preview')).toContainText('→')
  await expect(dialog.getByTestId('date-preview')).toContainText('2030')
  await expectNoSeriousViolations(page)
  await dialog.getByRole('button', { name: 'Change date' }).click()

  await expect(toast(page)).toContainText('Changed the date of 2 photos')
  expect(m.requests.filter((r) => r.method === 'POST' && r.path === '/api/assets/dates')).toHaveLength(1)
  // The new layout is on screen once focus, which was on a photo that has moved away, is on one that has not. Before
  // that the page has not changed yet, or is about to: checking it then would pass whatever happens next.
  const focused = () => page.evaluate(() => (document.activeElement as HTMLElement | null)?.closest<HTMLElement>('[role="gridcell"]')?.dataset.id)
  await expect.poll(async () => {
    const id = await focused()
    return !!id && !moved.includes(id)
  }).toBe(true)
  await page.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))))
  // The tile that was first on screen is still there, where it was: the page did not go after the focused photo.
  const after = (await anchorNow(page))!
  expect(after.id).toBe(before.id)
  expect(Math.abs(after.top - before.top)).toBeLessThan(3)
  // Both photos are now the newest: the first two tiles of the timeline.
  await page.evaluate(() => window.scrollTo(0, 0))
  await expect(page.locator('[role="gridcell"][data-index="0"]')).toHaveAttribute('data-id', new RegExp(`^(${moved.join('|')})$`))
  await expect(page.locator('[role="gridcell"][data-index="1"]')).toHaveAttribute('data-id', new RegExp(`^(${moved.join('|')})$`))
})

test('a scroll made just before the edited photos move is kept, not undone', async ({ page }) => {
  // The timeline looks at a scroll on the next animation frame. Slow frames (a busy machine) let the new layout land
  // first: it must keep the place the user has just scrolled to, not the one before it.
  await page.addInitScript(() => {
    const raf = window.requestAnimationFrame.bind(window)
    const slow = window as unknown as { slowFrames: boolean }
    window.requestAnimationFrame = (cb) => (slow.slowFrames ? window.setTimeout(() => raf(cb), 1500) : raf(cb))
  })
  await mockLibrary(page, dated(400))
  await page.goto('/')
  await scrollDown(page)
  await expect.poll(async () => (await anchorNow(page))?.index ?? 0).toBeGreaterThan(20)
  const id = (await anchorNow(page))!.id
  await page.locator(`[role="gridcell"][data-id="${id}"]`).getByRole('checkbox').click()
  await bar(page).getByRole('button', { name: 'Edit date' }).click()
  const dialog = page.getByRole('dialog', { name: 'Edit date and time' })
  await dialog.getByLabel('Date and time', { exact: true }).fill('2030-05-06T07:08:09')
  await page.evaluate(() => {
    ;(window as unknown as { slowFrames: boolean }).slowFrames = true
  })
  await dialog.getByRole('button', { name: 'Change date' }).click()
  await expect(toast(page)).toContainText('Changed the date of 1 photo')
  await page.evaluate(() => window.scrollTo(0, 0))
  await expect(page.locator('[role="gridcell"][data-index="0"]')).toHaveAttribute('data-id', id)
  expect(await page.evaluate(() => window.scrollY)).toBe(0)
})

test('the viewer edits one photo, shows it as edited, and reverts to the original date', async ({ page }) => {
  const m = await mockLibrary(page, library(6))
  await page.goto('/')
  await cell(page, 'IMG_0004').focus()
  await page.keyboard.press('Enter')
  const viewer = page.getByRole('dialog', { name: 'IMG_0004' })
  await expect(viewer).toBeVisible()
  await viewer.getByRole('button', { name: 'Edit date' }).click()

  const dialog = page.getByRole('dialog', { name: 'Edit date and time' })
  await expect(dialog).toBeVisible()
  await expect(dialog.getByRole('button', { name: 'Revert to original date' })).toHaveCount(0)
  await dialog.getByLabel('Date and time', { exact: true }).fill('2020-02-03T04:05:06')
  await expect(dialog.getByTestId('date-preview')).toContainText('1 photo:')
  await dialog.getByRole('button', { name: 'Change date' }).click()
  await expect(toast(page)).toContainText('Changed the date of 1 photo')
  await expect(viewer).toContainText('edited')
  const patch = m.requests.find((r) => r.method === 'PATCH' && r.path.endsWith('0004'))
  expect(patch?.headers['if-match']).toBe('"1"')
  expect(patch?.body).toEqual({ takenAt: { local: '2020-02-03T04:05:06' } })

  await viewer.getByRole('button', { name: 'Edit date' }).click()
  const again = page.getByRole('dialog', { name: 'Edit date and time' })
  await expect(again.getByText(/^Original: /)).toBeVisible()
  await again.getByRole('button', { name: 'Revert to original date' }).click()
  await expect(toast(page)).toContainText('Restored the original date of 1 photo')
  await expect(viewer).not.toContainText('edited')
})

test('shift mode previews a camera clock fix; a bad value is explained and nothing is sent', async ({ page }) => {
  const m = await mockLibrary(page, library(5))
  await page.goto('/')
  await expect(cell(page, 'IMG_0005')).toBeVisible()
  await page.getByRole('checkbox', { name: 'Select IMG_0005' }).click()
  await page.getByRole('checkbox', { name: 'Select IMG_0004' }).click()
  await bar(page).getByRole('button', { name: 'Edit date' }).click()
  const dialog = page.getByRole('dialog', { name: 'Edit date and time of 2 photos' })
  await dialog.getByRole('radio', { name: /Shift by an amount/ }).check()
  await expect(dialog.getByTestId('date-preview')).toContainText(/2 photos: .*10:05.* → .*11:05/)
  await dialog.getByLabel('Hours', { exact: true }).fill('-1')
  await expect(dialog.getByTestId('date-preview')).toContainText(/→ .*9:05/)

  await dialog.getByLabel('Hours', { exact: true }).fill('')
  await dialog.getByRole('button', { name: 'Change date' }).click()
  await expect(dialog.getByRole('alert')).toContainText('There is a problem')
  await expect(dialog.getByRole('alert')).toContainText('Enter whole numbers of days, hours or minutes, not all zero.')
  await expectNoSeriousViolations(page)
  expect(m.requests.filter((r) => r.path === '/api/assets/dates')).toHaveLength(0)

  // Keyboard: Escape closes the dialog and focus returns to where it was.
  await page.keyboard.press('Escape')
  await expect(dialog).toBeHidden()
  await expect(bar(page).getByRole('button', { name: 'Edit date' })).toBeFocused()
})

test('zone mode: pick a time zone from the list and keep the moment', async ({ page }) => {
  const m = await mockLibrary(page, library(3))
  await page.goto('/')
  await expect(cell(page, 'IMG_0003')).toBeVisible()
  await page.getByRole('checkbox', { name: 'Select IMG_0003' }).click()
  await bar(page).getByRole('button', { name: 'Edit date' }).click()
  const dialog = page.getByRole('dialog', { name: 'Edit date and time' })
  await dialog.getByRole('radio', { name: 'Change the time zone only' }).check()
  await dialog.getByLabel('Time zone', { exact: true }).selectOption('Asia/Tokyo')
  await dialog.getByRole('radio', { name: /Keep the moment/ }).check()
  await expect(dialog.getByTestId('date-preview')).toContainText('UTC+09:00')
  await dialog.getByRole('button', { name: 'Change date' }).click()
  await expect(toast(page)).toContainText('Changed the date of 1 photo')
  const call = m.requests.find((r) => r.path === '/api/assets/dates')
  expect(call?.body).toEqual({ assetIds: [expect.any(String)], mode: 'zone', timeZone: 'Asia/Tokyo', keep: 'instant' })
})

// A dialog whose action takes its opener away: focus goes to the photo now in that place, whichever comes first, the
// new layout or the dialog closing. The button is clicked without taking focus, as Safari clicks it.
for (const order of ['the photos move while the dialog is open', 'the photos move after the dialog closed'] as const) {
  test(`after a date edit focus is on the photo now in that place: ${order}`, async ({ page }) => {
    await page.addInitScript(() => {
      const real = window.fetch.bind(window)
      window.fetch = async (...args) => {
        const response = await real(...args)
        const gate = (window as unknown as { gate?: Promise<void> }).gate
        if (gate && String(args[0] instanceof Request ? args[0].url : args[0]).includes('/api/assets/dates')) await gate
        return response
      }
    })
    await mockLibrary(page, dated(400))
    let answerChanges!: () => void
    const changes = new Promise<void>((resolve) => (answerChanges = resolve))
    if (order === 'the photos move after the dialog closed') {
      await page.route('**/api/changes**', async (route) => {
        await changes
        await route.fallback()
      })
    }
    await page.goto('/')
    await scrollDown(page)
    await expect.poll(() => anchorNow(page)).toBeTruthy()
    const before = (await anchorNow(page))!
    const shown = await page.evaluate(() =>
      [...document.querySelectorAll<HTMLElement>('[role="gridcell"][data-index]')]
        .filter((el) => el.getBoundingClientRect().top > 0 && el.getBoundingClientRect().bottom < innerHeight)
        .map((el) => ({ id: el.dataset.id!, index: Number(el.dataset.index) }))
        .sort((x, y) => x.index - y.index),
    )
    const moved = shown.slice(-2)
    for (const { id } of moved) await page.locator(`[role="gridcell"][data-id="${id}"]`).getByRole('checkbox').click()
    const last = page.locator(`[role="gridcell"][data-id="${moved[0]!.id}"]`)
    await last.focus()
    await bar(page).getByRole('button', { name: 'Edit date' }).dispatchEvent('click')
    const dialog = page.getByRole('dialog', { name: 'Edit date and time of 2 photos' })
    await dialog.getByLabel('Date and time', { exact: true }).fill('2030-05-06T07:08:09')

    const whileOpen = order === 'the photos move while the dialog is open'
    if (whileOpen) {
      await page.evaluate(() => {
        const w = window as unknown as { gate: Promise<void>; openGate: () => void }
        w.gate = new Promise((resolve) => (w.openGate = resolve))
      })
    }
    await dialog.getByRole('button', { name: 'Change date' }).click()
    if (whileOpen) {
      // The server has made the change; this client learns of it as it would after a reconnect.
      await page.evaluate(() => window.dispatchEvent(new Event('online')))
      await expect(page.locator(`[role="gridcell"][data-id="${moved[0]!.id}"]`)).toHaveCount(0)
      await expect(dialog).toBeVisible()
      await page.evaluate(() => (window as unknown as { openGate: () => void }).openGate())
      await expect(dialog).toHaveCount(0)
    } else {
      await expect(dialog).toHaveCount(0)
      answerChanges()
      await expect(page.locator(`[role="gridcell"][data-id="${moved[0]!.id}"]`)).toHaveCount(0)
    }

    // The last focused photo moved away: the one now at its index has focus, and the page has not moved.
    await expect.poll(() => page.evaluate(() => (document.activeElement as HTMLElement | null)?.dataset.index)).toBe(String(moved[0]!.index))
    const after = (await anchorNow(page))!
    expect(after.id).toBe(before.id)
    expect(Math.abs(after.top - before.top)).toBeLessThan(3)
  })
}

test('after a move to the trash focus is on the photo now in that place', async ({ page }) => {
  await mockLibrary(page, dated(400))
  await page.goto('/')
  await scrollDown(page)
  await expect.poll(() => anchorNow(page)).toBeTruthy()
  const at = (await anchorNow(page))!.index + 2
  const tile = page.locator(`[role="gridcell"][data-index="${at}"]`)
  const id = (await tile.getAttribute('data-id'))!
  await tile.getByRole('checkbox').click()
  await tile.focus()
  await bar(page).getByRole('button', { name: 'Move to Trash' }).dispatchEvent('click')
  await page.getByRole('dialog').getByRole('button', { name: 'Move to Trash' }).click()
  await expect(page.locator(`[role="gridcell"][data-id="${id}"]`)).toHaveCount(0)
  await expect.poll(() => page.evaluate(() => (document.activeElement as HTMLElement | null)?.dataset.index)).toBe(String(at))
})
