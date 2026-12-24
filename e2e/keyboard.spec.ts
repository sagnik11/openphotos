import { expect as baseExpect, test, type Locator, type Page } from '@playwright/test'
import { COMMAND_IDS, type CommandId } from '../src/keys/shortcuts'
import { expectNoSeriousViolations } from './a11y'
import { idOf, loaded, makeRow, mockLibrary, type Row } from './libraryMock'
import { mockMap } from './mapMock'
import { mockMl } from './mlMock'
import { mockPeople, personId } from './peopleMock'
import { mockPlaces } from './placesMock'

// Every action of the keyboard tables (OP-040, 04-browse-sort-filter.md section 9), done with the keyboard alone:
// nothing here clicks, taps or calls focus(). Each test names the commands of `src/keys/shortcuts.ts` it performs,
// and the first one checks that together they are all of them.

const expect = baseExpect.configure({ timeout: 15_000 })
test.describe.configure({ timeout: 90_000 })

const COVERS = {
  global: ['search', 'openFilters', 'goPhotos', 'goAlbums', 'goMap', 'goPlaces', 'jumpDate', 'viewTimeline', 'viewList', 'viewBento', 'groupDay', 'groupMonth', 'groupYear', 'upload', 'help', 'regions'],
  grid: ['gridMove', 'gridRowEnds', 'gridEnds', 'gridPage', 'gridGroup', 'open', 'toggle', 'extend', 'rangeClick', 'selectAll', 'clearSelection', 'info'],
  actions: ['favorite', 'addToAlbum', 'setLocation', 'trash', 'undo'],
  reorder: ['reorder'],
  list: ['listRow', 'listCell', 'listOpen', 'listSort', 'listResize'],
  viewer: ['viewerStep', 'viewerEnds', 'viewerClose', 'viewerFavorite', 'viewerAddToAlbum', 'viewerTrash', 'viewerInfo', 'viewerSetLocation', 'viewerShare', 'viewerDownload', 'zoomIn', 'zoomOut', 'zoomFit', 'zoomActual', 'pan', 'fullscreen'],
  video: ['playPause', 'mute', 'seek'],
  filters: ['filterMove', 'filterOpen', 'filterToggle', 'filterClose', 'removeChip'],
  people: ['personRename', 'personMerge', 'personYes', 'personNo', 'personSkip'],
} satisfies Record<string, CommandId[]>

test('the tests below cover every shortcut', () => {
  expect(Object.values(COVERS).flat().sort()).toEqual([...COMMAND_IDS].sort())
})

/** `n` photos, newest first, over two years and two months. */
function library(n: number): Row[] {
  return Array.from({ length: n }, (_, i) => {
    const at = i + 1
    const month = at > n / 2 ? '2024-03' : at > n / 4 ? '2024-02' : '2023-07'
    // Later days for higher n, so n sorts the library.
    const day = String(Math.ceil((at * 27) / n)).padStart(2, '0')
    return makeRow(at, {
      sortKey: `${month}-${day}T10:00:00.${String(at).padStart(6, '0')}`,
      takenAt: { local: `${month}-${day}T10:00:00`, tzOffsetMin: 0, source: 'exif' },
    })
  })
}

const grid = (page: Page) => page.getByRole('grid')
const focused = (page: Page) => page.locator(':focus')
const selectedText = (page: Page) => page.locator('.selection-bar__count')
const focusedId = (page: Page) => page.evaluate(() => document.activeElement?.closest('[data-id]')?.getAttribute('data-id') ?? null)
const press = async (page: Page, ...keys: string[]) => {
  for (const key of keys) await page.keyboard.press(key)
}

async function open(page: Page, rows = library(40), url = '/') {
  const mock = await mockLibrary(page, rows)
  await page.goto(url)
  await expect.poll(() => loaded(page)).toBe(rows.length)
  await expect(grid(page).locator('[tabindex="0"]').first()).toBeAttached()
  return mock
}

/** F6 until the grid's tab stop has focus. */
async function intoGrid(page: Page) {
  await expect(async () => {
    await page.keyboard.press('F6')
    await expect(page.locator('[role="grid"] :focus')).toHaveCount(1, { timeout: 500 })
  }).toPass()
}

/** Tab until `target` has focus. */
async function tabTo(page: Page, target: Locator, key = 'Tab') {
  await expect(target).toBeVisible()
  for (let i = 0; i < 80; i++) {
    if (await target.evaluate((el) => el === document.activeElement)) return
    await page.keyboard.press(key)
  }
  await expect(target).toBeFocused()
}

test('global: search, the filter bar, regions, going places, views, grouping, a date, adding and the list of keys', async ({ page }) => {
  const mock = await mockLibrary(page, library(40))
  await mockPlaces(page, mock)
  await mockMap(page, mock)
  await page.goto('/')
  await expect.poll(() => loaded(page)).toBe(40)

  // search
  const search = page.getByRole('textbox', { name: 'Search photos' })
  await press(page, '/')
  await expect(search).toBeFocused()
  // Single keys are typed, not obeyed, in a text field.
  // (One at a time: each letter goes to the address and back before the next.)
  for (const [i, key] of [...'?uvx'].entries()) {
    await press(page, key)
    await expect(search).toHaveValue('?uvx'.slice(0, i + 1))
  }
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await press(page, 'ControlOrMeta+a', 'Backspace')
  await expect.poll(() => new URL(page.url()).searchParams.get('q')).toBeNull()
  await expect.poll(() => loaded(page)).toBe(40)
  // The whole list is back and drawn: nothing of the search is still on its way.
  await expect(page.getByRole('status').filter({ hasText: /results|Updating/ })).toHaveCount(0)
  await expect(page.locator('.timeline.is-stale')).toHaveCount(0)
  await expect(page.locator('[role="gridcell"][data-id="' + idOf(40) + '"]')).toBeVisible()

  // regions: from the search box (in the top bar) to the filter bar, the content, and back.
  await press(page, 'F6')
  await expect(page.locator('.filter-bar :focus')).toHaveCount(1)
  await press(page, 'F6')
  await expect(page.locator('[role="grid"] :focus')).toHaveCount(1)
  await press(page, 'Shift+F6')
  await expect(page.locator('.filter-bar :focus')).toHaveCount(1)
  await press(page, 'Shift+F6')
  await expect(page.locator('.topbar :focus')).toHaveCount(1)
  await press(page, 'F6', 'F6')

  // openFilters
  await press(page, 'f')
  await expect(page.locator('[data-facet-trigger]').first()).toBeFocused()

  // viewList, viewBento, viewTimeline
  await press(page, 'v', 'l')
  await expect(grid(page)).toHaveAttribute('data-view', 'list')
  await press(page, 'v', 'b')
  await expect(grid(page)).toHaveAttribute('data-view', 'bento')
  await press(page, 'v', 't')
  await expect(grid(page)).toHaveAttribute('data-view', 'justified')

  // groupDay, groupMonth, groupYear
  const radio = (name: string) => page.getByRole('radio', { name })
  await press(page, '3')
  await expect(radio('Year')).toHaveAttribute('aria-checked', 'true')
  await press(page, '2')
  await expect(radio('Month')).toHaveAttribute('aria-checked', 'true')
  await press(page, '1')
  await expect(radio('Day')).toHaveAttribute('aria-checked', 'true')

  // jumpDate
  await press(page, 'g', 'd')
  const jump = page.getByRole('dialog', { name: 'Jump to date' })
  await expect(jump.getByLabel('Date')).toBeFocused()
  await jump.getByLabel('Date').fill('2023-07-31')
  await press(page, 'Enter')
  await expect(jump).toHaveCount(0)
  await expect(page.locator('[role="gridcell"]:focus')).toHaveAttribute('aria-label', /Jul \d+, 2023/)

  // help: the list is drawn from the same source as the handlers.
  await press(page, '?')
  const help = page.getByRole('dialog', { name: 'Keyboard shortcuts' })
  await expect(help.locator('[data-command]')).toHaveCount(COMMAND_IDS.length - COVERS.people.length) // this server has no people
  await expectNoSeriousViolations(page)
  await press(page, 'Escape')
  await expect(help).toHaveCount(0)

  // upload: the menu opens with its first choice focused.
  await press(page, 'u')
  await expect(page.getByRole('menuitem').first()).toBeFocused()
  await press(page, 'Escape')
  await expect(page.getByRole('menuitem')).toHaveCount(0)

  // goAlbums, goPlaces, goMap, goPhotos ("G then A" goes to Albums; it does not add to an album).
  await press(page, 'g', 'a')
  await expect(page).toHaveURL(/\/albums$/)
  await press(page, 'g', 'l')
  await expect(page).toHaveURL(/\/places/)
  await press(page, 'g', 'm')
  await expect(page).toHaveURL(/\/map/)
  await press(page, 'g', 'p')
  await expect(page).toHaveURL(/\/$/)
})

test('grid: every movement, opening, selecting and Select all, without loading what is not near', async ({ page }) => {
  await page.setViewportSize({ width: 1100, height: 700 })
  await open(page, library(400))
  await intoGrid(page)
  const first = idOf(400)
  const cell = page.locator('[role="gridcell"]:focus')
  await expect.poll(() => focusedId(page)).toBe(first)
  await expect(grid(page).locator('[tabindex="0"]')).toHaveCount(1)

  // gridMove
  await press(page, 'ArrowRight')
  await expect.poll(() => focusedId(page)).toBe(idOf(399))
  await press(page, 'ArrowLeft', 'ArrowDown')
  await expect.poll(() => focusedId(page)).not.toBe(first)
  await press(page, 'ArrowUp')
  await expect.poll(() => focusedId(page)).toBe(first)
  // gridRowEnds
  await press(page, 'End')
  const rowEnd = await focusedId(page)
  expect(rowEnd).not.toBe(first)
  await press(page, 'Home')
  await expect.poll(() => focusedId(page)).toBe(first)
  // gridEnds: to the last photo, which was not in the page.
  await press(page, 'ControlOrMeta+End')
  await expect.poll(() => focusedId(page)).toBe(idOf(1))
  await press(page, 'ControlOrMeta+Home')
  await expect.poll(() => focusedId(page)).toBe(first)
  // gridPage
  await press(page, 'PageDown')
  await expect.poll(() => focusedId(page)).not.toBe(first)
  await press(page, 'PageUp')
  await expect(cell).toBeInViewport()
  await press(page, 'ControlOrMeta+Home')
  // gridGroup
  await press(page, 'Alt+ArrowDown')
  await expect.poll(() => focusedId(page)).not.toBe(first)
  await press(page, 'Alt+ArrowUp')
  await expect.poll(() => focusedId(page)).toBe(first)

  // open, then back to where it came from.
  await press(page, 'Enter')
  await expect(page.getByRole('dialog', { name: 'IMG_0400' })).toBeVisible()
  await press(page, 'Escape')
  await expect.poll(() => focusedId(page)).toBe(first)

  // toggle: Space and X.
  await press(page, 'Space')
  await expect(selectedText(page)).toHaveText('1 selected')
  await press(page, 'x')
  await expect(selectedText(page)).toHaveText('')
  // extend: from the focused photo.
  await press(page, 'Shift+ArrowRight')
  await expect(selectedText(page)).toHaveText('2 selected')
  // clearSelection
  await press(page, 'Escape')
  await expect(selectedText(page)).toHaveText('')

  // rangeClick: Shift with a click selects from the last focused tile. (The one place with a mouse: it is a click.)
  await press(page, 'ControlOrMeta+Home')
  await grid(page).locator(`[data-id="${idOf(397)}"]`).click({ modifiers: ['Shift'] })
  await expect(selectedText(page)).toHaveText('4 selected')
  await press(page, 'Escape')

  // info: the viewer with its panel.
  await intoGrid(page)
  const from = await focusedId(page)
  await press(page, 'i')
  await expect(page.locator('.lightbox-panel')).toBeVisible()
  // The viewer closes through the history, a moment after the key: the grid's keys come back with it.
  await press(page, 'Escape')
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect.poll(() => focusedId(page)).toBe(from)

  // selectAll
  await press(page, 'ControlOrMeta+a')
  await expect(selectedText(page)).toHaveText('400 selected')
  // The selection bar is a toolbar with one tab stop, and the count is not inside it.
  const bar = page.getByRole('toolbar', { name: 'Selection actions' })
  await expect(bar).not.toContainText('selected')
  await press(page, 'Escape')
})

test('Select all of more than 1,000 says how many and asks first', async ({ page }) => {
  await open(page, library(1200))
  await press(page, 'ControlOrMeta+a')
  const ask = page.getByRole('dialog', { name: 'Select all 1,200 photos?' })
  await expect(ask).toContainText('including the ones not on screen')
  await expectNoSeriousViolations(page)
  await press(page, 'Escape')
  await expect(ask).toHaveCount(0)
  await expect(selectedText(page)).toHaveText('')
  await press(page, 'ControlOrMeta+a')
  await tabTo(page, ask.getByRole('button', { name: 'Select 1,200' }))
  await press(page, 'Enter')
  await expect(selectedText(page)).toHaveText('1,200 selected')
})

test('jump to a date while the new grouping is still being laid out: focus gets there', async ({ page }) => {
  // The layout comes from a worker: hold its answer back, as a slow machine would.
  await page.addInitScript(() => {
    const post = Worker.prototype.postMessage as (...args: unknown[]) => void
    Worker.prototype.postMessage = function (this: Worker, ...args: unknown[]) {
      if ((window as unknown as { late?: boolean }).late) setTimeout(() => post.apply(this, args), 1500)
      else post.apply(this, args)
    }
  })
  await open(page)
  await press(page, '3')
  await expect(page.getByRole('radio', { name: 'Year' })).toHaveAttribute('aria-checked', 'true')
  await page.evaluate(() => Object.assign(window, { late: true }))
  await press(page, '1', 'g', 'd')
  const jump = page.getByRole('dialog', { name: 'Jump to date' })
  await jump.getByLabel('Date').fill('2023-07-31')
  await press(page, 'Enter')
  await expect(page.locator('[role="gridcell"]:focus')).toHaveAttribute('aria-label', /Jul \d+, 2023/)
})

test('a photo that was jumped to keeps the focus through layouts that arrive after it', async ({ page }) => {
  // Every layout is held back a moment, and `waiting` counts those that have not arrived.
  await page.addInitScript(() => {
    const w = window as unknown as { late?: boolean; waiting: number }
    w.waiting = 0
    const post = Worker.prototype.postMessage as (...args: unknown[]) => void
    const heard = new WeakSet<Worker>()
    Worker.prototype.postMessage = function (this: Worker, ...args: unknown[]) {
      if (!w.late) return post.apply(this, args)
      if (!heard.has(this)) this.addEventListener('message', () => w.waiting--)
      heard.add(this)
      w.waiting++
      setTimeout(() => post.apply(this, args), 250)
    }
  })
  // One month, so the last photo is far down by day and near by year.
  await open(page, Array.from({ length: 40 }, (_, i) => makeRow(i + 1)))
  await page.evaluate(() => Object.assign(window, { late: true }))
  await press(page, '3', '2', '1')
  await expect(page.getByRole('radio', { name: 'Day' })).toHaveAttribute('aria-checked', 'true')
  await press(page, 'g', 'd')
  await page.getByRole('dialog', { name: 'Jump to date' }).getByLabel('Date').fill('2023-07-31')
  await press(page, 'Enter')
  await expect.poll(() => focusedId(page)).toBe(idOf(1))
  await expect.poll(() => page.evaluate(() => (window as unknown as { waiting: number }).waiting)).toBe(0)
  await page.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))))
  await expect.poll(() => focusedId(page)).toBe(idOf(1))
  await expect(focused(page)).toBeInViewport()
})

test('actions: favorite, add to an album, Move to Trash and Undo, on the focused photo', async ({ page }) => {
  const mock = await mockLibrary(page, library(6))
  mock.albums.push({ id: 'al1', name: 'Goa', members: new Set() })
  await page.goto('/')
  await expect.poll(() => loaded(page)).toBe(6)
  await intoGrid(page)

  // favorite
  await press(page, 's')
  await expect.poll(() => mock.requests.filter((r) => r.method === 'PUT' && r.path.endsWith('/favorite')).map((r) => r.path)).toEqual([`/api/assets/${idOf(6)}/favorite`])

  // addToAlbum
  await press(page, 'a')
  const picker = page.getByRole('dialog', { name: 'Add 1 photo to an album' })
  await tabTo(page, picker.getByRole('button', { name: /Goa/ }))
  await press(page, 'Enter')
  await expect.poll(() => [...mock.albums[0]!.members]).toEqual([idOf(6)])

  // setLocation
  await intoGrid(page)
  await press(page, 'l')
  await expect(page.locator('.location-dialog')).toBeVisible()
  await press(page, 'Escape')
  await expect(page.locator('.location-dialog')).toHaveCount(0)

  // trash: asks, then focus goes to the photo in its place.
  await intoGrid(page)
  await press(page, 'Delete')
  const confirm = page.getByRole('dialog', { name: 'Move 1 photo to Trash?' })
  await tabTo(page, confirm.getByRole('button', { name: 'Move to Trash' }))
  await press(page, 'Enter')
  await expect.poll(() => loaded(page)).toBe(5)
  await expect.poll(() => focusedId(page)).toBe(idOf(5))

  // undo
  await press(page, 'ControlOrMeta+z')
  await expect.poll(() => loaded(page)).toBe(6)

  // Backspace does the same as Delete.
  await press(page, 'Backspace')
  await expect(confirm).toBeVisible()
})

test('reorder: in album order the keys move the focused photo', async ({ page }) => {
  const mock = await mockLibrary(page, library(6))
  mock.albums.push({ id: 'al1', name: 'Goa', members: new Set([1, 2, 3].map((n) => idOf(n))) })
  await page.goto('/albums/al1?sort=album')
  await expect.poll(() => loaded(page)).toBe(3)
  await intoGrid(page)
  const first = await focusedId(page)
  await press(page, 'ControlOrMeta+Shift+ArrowRight')
  await expect(page.getByText('Moved to position 2 of 3.')).toBeAttached()
  await expect.poll(() => focusedId(page)).toBe(first)
})

test('list: rows, cells, opening, sorting and resizing from a header', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 800 })
  await open(page, library(20), '/?view=list')
  await expect(grid(page)).toHaveAttribute('data-view', 'list')
  await intoGrid(page)
  const row = () => focused(page).locator('xpath=ancestor-or-self::*[@role="row"][1]')
  await expect(row()).toHaveAttribute('aria-rowindex', /^[12]$/)
  // From the header into the rows, if F6 landed there.
  if ((await row().getAttribute('aria-rowindex')) === '1') await press(page, 'ArrowDown')
  await expect(row()).toHaveAttribute('aria-rowindex', '2')
  // listRow
  await press(page, 'ArrowDown')
  await expect(row()).toHaveAttribute('aria-rowindex', '3')
  await press(page, 'ArrowUp')
  // listCell
  await press(page, 'End')
  const last = await focused(page).getAttribute('data-col')
  await press(page, 'Home')
  await expect(focused(page)).toHaveAttribute('data-col', 'select')
  await press(page, 'ArrowRight')
  await expect(focused(page)).toHaveAttribute('data-col', 'name')
  await press(page, 'ArrowRight', 'ArrowLeft')
  await expect(focused(page)).toHaveAttribute('data-col', 'name')
  expect(last).not.toBe('name')
  // listOpen
  await press(page, 'Enter')
  await expect(page.getByRole('dialog')).toBeVisible()
  await press(page, 'Escape')
  await expect(page.getByRole('dialog')).toHaveCount(0)
  // listSort, listResize
  await press(page, 'ArrowUp')
  const header = page.getByRole('columnheader', { name: 'Name' })
  await expect(header).toBeFocused()
  await press(page, 'Enter')
  await expect(header).toHaveAttribute('aria-sort', 'ascending')
  await expect(header).toBeFocused()
  const date = page.getByRole('columnheader', { name: 'Date taken' })
  await press(page, 'ArrowRight')
  const width = async () => (await date.boundingBox())!.width
  const before = await width()
  await press(page, 'Alt+ArrowRight')
  await expect.poll(width).toBeGreaterThan(before)
})

test('viewer: stepping, the actions, zoom, pan and full screen', async ({ page }) => {
  await page.addInitScript(() => {
    const calls: string[] = []
    Object.assign(window, { calls })
    Element.prototype.requestFullscreen = async () => void calls.push('fullscreen')
    Object.defineProperty(navigator, 'share', { configurable: true, value: async () => void calls.push('share') })
    Object.defineProperty(navigator, 'canShare', { configurable: true, value: () => true })
  })
  const mock = await mockLibrary(page, library(4))
  mock.albums.push({ id: 'al1', name: 'Goa', members: new Set() })
  await page.goto('/')
  await expect.poll(() => loaded(page)).toBe(4)
  await intoGrid(page)
  await press(page, 'Enter')
  const viewer = (name: string) => page.getByRole('dialog', { name })
  await expect(viewer('IMG_0004')).toBeVisible()
  await expect(page.locator('.zoom-stage')).toHaveAttribute('data-ready', 'true')

  // viewerStep, viewerEnds
  await press(page, 'ArrowRight')
  await expect(viewer('IMG_0003')).toBeVisible()
  await press(page, 'ArrowLeft')
  await expect(viewer('IMG_0004')).toBeVisible()
  await press(page, 'End')
  await expect(viewer('IMG_0001')).toBeVisible()
  await press(page, 'Home')
  await expect(viewer('IMG_0004')).toBeVisible()

  // zoomIn, pan, zoomFit, zoomActual, zoomOut
  await expect(page.locator('.zoom-stage')).toHaveAttribute('data-ready', 'true')
  const picture = () => page.locator('.lightbox-stage').evaluate((el) => [...el.querySelectorAll<HTMLElement>('[style*="transform"]')].map((e) => e.style.transform).join('|'))
  const fit = await picture()
  // Far enough in that there is something to pan to. Without the zoom animation: a key that lands while it runs
  // zooms on from where the picture is then, so on a slow machine several presses add up to little.
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await press(page, '+', '+', '+', '+', '+', '+')
  await expect.poll(picture).not.toBe(fit)
  const zoomed = await picture()
  await press(page, 'Shift+ArrowRight', 'Shift+ArrowDown')
  await expect.poll(picture).not.toBe(zoomed)
  await expect(viewer('IMG_0004')).toBeVisible()
  await press(page, '0')
  await expect.poll(picture).toBe(fit)
  await press(page, '1', '-')
  await press(page, '0')

  // viewerInfo
  const panel = page.locator('.lightbox-panel')
  const was = await panel.count()
  await press(page, 'i')
  await expect(panel).toHaveCount(was ? 0 : 1)

  // fullscreen, viewerShare, viewerDownload
  await press(page, 'f')
  await press(page, 'Shift+S')
  await expect.poll(() => page.evaluate(() => (window as unknown as { calls: string[] }).calls)).toEqual(['fullscreen', 'share'])
  await press(page, 'd')
  await expect.poll(() => mock.downloads.map((d) => d.id)).toEqual([idOf(4)])

  // viewerSetLocation
  await press(page, 'l')
  await expect(page.locator('.location-dialog')).toBeVisible()
  await press(page, 'Escape')
  await expect(page.locator('.location-dialog')).toHaveCount(0)
  await expect(page.locator('.lightbox :focus')).toHaveCount(1)

  // viewerFavorite
  await press(page, 's')
  await expect.poll(() => mock.requests.filter((r) => r.method === 'PUT' && r.path.endsWith('/favorite')).length).toBe(1)
  // viewerAddToAlbum
  await press(page, 'a')
  const picker = page.getByRole('dialog', { name: 'Add 1 photo to an album' })
  await tabTo(page, picker.getByRole('button', { name: /Goa/ }))
  await press(page, 'Enter')
  await expect.poll(() => [...mock.albums[0]!.members]).toEqual([idOf(4)])
  // viewerTrash
  await expect(picker).toHaveCount(0)
  // (Focus comes back a moment after the picker has gone.)
  await expect(page.locator('.lightbox :focus')).toHaveCount(1)
  await press(page, 'Delete')
  await expect(page.getByRole('dialog', { name: 'Move 1 photo to Trash?' })).toBeVisible()
  await press(page, 'Escape')
  await expect(page.getByRole('dialog', { name: 'Move 1 photo to Trash?' })).toHaveCount(0)
  await expect(page.locator('.lightbox :focus')).toHaveCount(1)
  // viewerClose: focus returns to the tile.
  await press(page, 'Escape')
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect.poll(() => focusedId(page)).toBe(idOf(4))
})

test('video: play or pause, mute and skip while it has focus', async ({ page }) => {
  await page.addInitScript(() => {
    HTMLMediaElement.prototype.play = async function () {
      ;(this as HTMLMediaElement).dataset.played = 'yes'
    }
  })
  await open(page, [
    makeRow(1, { kind: 'video', mime: 'video/mp4', durationMs: 60_000, videoStatus: 'ready', variants: { original: 'o1', thumb: 't1', preview: 'p1', video: 'v1', poster: 'q1' } }),
  ])
  await intoGrid(page)
  await press(page, 'Enter')
  const video = page.locator('video')
  await tabTo(page, video)
  // playPause
  await press(page, 'k')
  await expect(video).toHaveAttribute('data-played', 'yes')
  // mute
  await press(page, 'm')
  await expect.poll(() => video.evaluate((v: HTMLVideoElement) => v.muted)).toBe(true)
  // seek
  await press(page, 'ArrowRight')
  await expect.poll(() => video.evaluate((v: HTMLVideoElement) => v.currentTime)).toBeGreaterThan(0)
  await expect(page.getByRole('dialog')).toHaveCount(1)
})

test('filters: move along the bar, open, tick, close, and remove the last chip', async ({ page }) => {
  await open(page)
  await press(page, 'f')
  const triggers = page.locator('[data-facet-trigger]')
  // filterMove
  await press(page, 'ArrowRight')
  await expect(triggers.nth(1)).toBeFocused()
  await press(page, 'End')
  await press(page, 'Home')
  await expect(triggers.first()).toBeFocused()
  await press(page, 'ArrowRight')
  // filterOpen, filterToggle, filterClose
  await press(page, 'ArrowDown')
  const popover = page.getByRole('dialog', { name: 'Type' })
  await expect(popover.getByRole('checkbox').first()).toBeFocused()
  await press(page, 'Space')
  await expect.poll(() => new URL(page.url()).searchParams.get('type')).not.toBeNull()
  await press(page, 'Escape')
  await expect(popover).toHaveCount(0)
  await expect(triggers.nth(1)).toBeFocused()
  // removeChip
  // The page has the new filter once its links carry it (the chips show a moment before).
  await expect(page.getByRole('navigation', { name: 'Library', exact: true }).getByRole('link', { name: 'Map' })).toHaveAttribute('href', '/map?type=photo')
  await press(page, '/', 'Backspace')
  await expect.poll(() => new URL(page.url()).searchParams.get('type')).toBeNull()
})

test('people: naming, merging and answering suggestions', async ({ page }) => {
  const mock = await mockLibrary(page, library(12))
  await mockMl(page, mock, { people: { available: true } })
  const people = await mockPeople(page, mock, [[1, 2, 3], [4, 5, 6], [7, 8, 9]], ['Mina', null, null])
  await page.goto('/people')
  const dialog = page.getByRole('dialog')
  await tabTo(page, page.getByRole('button', { name: 'Add name' }).first())
  await press(page, 'F2')
  await expect(dialog.getByRole('textbox', { name: 'Name' })).toBeFocused()
  await page.keyboard.type('Otto')
  await press(page, 'Enter')
  await expect(dialog).toHaveCount(0)
  // The button is gone, and focus is on the person it named.
  await expect(page.getByRole('link', { name: /^Otto/ })).toBeFocused()

  await tabTo(page, page.getByRole('button', { name: 'Select' }), 'Shift+Tab')
  await press(page, 'Enter')
  await expect(page.getByRole('checkbox', { name: /^Mina/ })).toBeFocused()
  await press(page, 'Space')
  await tabTo(page, page.getByRole('checkbox', { name: /^Otto/ }))
  await press(page, 'Space', 'm')
  await tabTo(page, dialog.getByRole('button', { name: 'Merge' }))
  await press(page, 'Enter')
  await expect(page.getByRole('link', { name: /^Mina/ })).toContainText('6 photos')
  await expect(page.getByRole('link', { name: /^Mina/ })).toBeFocused()

  await press(page, '?')
  await expect(dialog.locator('[data-command]')).toHaveCount(COMMAND_IDS.length)
  await press(page, 'Escape')

  const same = (a: number, b: number) => ({ kind: 'same' as const, a: { ...people.person(1), id: personId(a) }, b: { ...people.person(3), id: personId(b) } })
  people.suggestions = [same(1, 3), same(1, 4), same(1, 5)]
  await page.goto('/people?tab=suggestions')
  for (const [key, left] of [['ArrowRight', '2 questions left'], ['y', 'The last question'], ['n', 'No questions left']] as const) {
    await page.waitForTimeout(450) // two presses in a hurry are one answer
    await press(page, key)
    await expect(page.getByText(left)).toBeVisible()
  }
  await expect.poll(() => people.sent.slice(-2).map((s) => (s.body as { answer: string }).answer)).toEqual(['yes', 'no'])
})

test('single-key shortcuts can be turned off, and the choice is kept', async ({ page }) => {
  await open(page)
  await press(page, '?')
  const help = page.getByRole('dialog', { name: 'Keyboard shortcuts' })
  const toggle = help.getByRole('switch', { name: 'Single-key shortcuts' })
  await tabTo(page, toggle)
  await press(page, 'Space')
  await expect(toggle).toHaveAttribute('aria-checked', 'false')
  await press(page, 'Escape')
  await page.reload()
  await expect.poll(() => loaded(page)).toBe(40)

  // ("/" is checked in shortcuts.test.ts: turned off, it is the browser's again, and Firefox's Quick Find takes focus.)
  await press(page, '?', 'f', 'u', 'v', 'l')
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(page.getByRole('menuitem')).toHaveCount(0)
  await expect(grid(page)).toHaveAttribute('data-view', 'justified')
  await intoGrid(page)
  await press(page, 's', 'x', 'i')
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(selectedText(page)).toHaveText('')
  // Keys that are not characters, and those with Ctrl, still work.
  await press(page, 'Space')
  await expect(selectedText(page)).toHaveText('1 selected')
  await press(page, 'Escape', 'ControlOrMeta+a')
  await expect(selectedText(page)).toHaveText('40 selected')

  // The way back without "?": a button that shows when it has focus.
  const show = page.getByRole('button', { name: 'Show keyboard shortcuts' })
  await press(page, 'Escape')
  await page.goto('/')
  await expect.poll(() => loaded(page)).toBe(40)
  await press(page, 'Tab')
  await tabTo(page, show)
  await press(page, 'Enter')
  await expect(help).toBeVisible()
})
