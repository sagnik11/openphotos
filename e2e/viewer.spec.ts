import { expect as baseExpect, test, type Page } from '@playwright/test'
import { expectNoSeriousViolations } from './a11y'
import { idOf, makeRow, mockLibrary, solidPng, type Mock } from './libraryMock'

// The viewer (OP-039) against the mocked server: what it fetches (the preview on open, deep-zoom tiles only past the
// preview's resolution, a bounded number of them, never the original), zoom, keyboard, the info panel and axe.

const expect = baseExpect.configure({ timeout: 15_000 })
test.describe.configure({ timeout: 90_000 })
test.use({ viewport: { width: 1280, height: 720 } })

/** A 24 MP photo with a tile pyramid (6000 x 4000: levels 9 to 13, 96 tiles at full size), between two small ones. */
const BIG = 2
async function library(page: Page): Promise<Mock> {
  const rows = [
    makeRow(1),
    makeRow(BIG, { fileName: 'DSC_0002.JPG', width: 6000, height: 4000, variants: { original: 'o2', thumb: 't2', preview: 'p2', tiles: 'z2' } }),
    makeRow(3),
  ]
  const m = await mockLibrary(page, rows)
  // The server's preview of a 6000 px photo is 2048 px wide.
  m.previews.set(idOf(BIG), solidPng(2048, 1365))
  m.tileDelayMs = 150
  m.details.set(idOf(BIG), {
    previewSource: 'image',
    bytes: 14_200_000,
    metadata: {
      cameraMake: 'Nikon',
      cameraModel: 'Z 8',
      lens: 'NIKKOR Z 24-70mm f/2.8 S',
      exposureTimeS: 0.004,
      fNumber: 2.8,
      iso: 400,
      focalLengthMm: 50,
      focalLength35mm: 50,
      latitude: 48.8584,
      longitude: 2.2945,
      altitude: null,
    },
  })
  return m
}

const openTile = (page: Page, name: string) => page.getByRole('button', { name: `Open ${name}`, exact: true })
const stage = (page: Page) => page.getByRole('dialog').locator('.zoom-stage')
const originals = (m: Mock) => m.requests.filter((r) => /\/original$/.test(r.path))
const manifests = (m: Mock) => m.requests.filter((r) => r.path.endsWith('/tiles/manifest'))
const scale = (page: Page) => stage(page).getAttribute('data-scale').then(Number)
/** Waits until no new tile request has come for `quiet` ms. */
async function settled(m: Mock, quiet = 600) {
  let last = -1
  await expect
    .poll(
      async () => {
        const n = m.tileRequests.length
        const same = n === last
        last = n
        return same
      },
      { intervals: [quiet] },
    )
    .toBe(true)
}

test('opening fetches the preview only; zooming past it loads a bounded set of tiles; the original is never fetched', async ({ page }) => {
  const m = await library(page)
  await page.goto('/')
  await openTile(page, 'DSC_0002').click()
  const dialog = page.getByRole('dialog', { name: 'DSC_0002' })
  await expect(dialog).toBeVisible()
  const image = dialog.locator('.lightbox-media img')
  await expect.poll(() => image.evaluate((img: HTMLImageElement) => img.complete && img.naturalWidth)).toBe(2048)
  await expect(stage(page)).toHaveAttribute('data-ready', 'true')
  await page.waitForTimeout(500)
  // On open: the preview, no manifest, no tile, no original.
  expect(m.requests.some((r) => r.path === `/api/assets/${idOf(BIG)}/preview`)).toBe(true)
  expect(manifests(m)).toHaveLength(0)
  expect(m.tileRequests).toHaveLength(0)
  expect(originals(m)).toHaveLength(0)

  // Zooming in a step from fit still shows the preview at or below its own resolution: no tiles yet.
  const fit = await scale(page)
  expect(fit).toBeLessThan(0.2)
  await page.keyboard.press('+')
  await expect.poll(() => scale(page)).toBeGreaterThan(fit * 1.4)
  await page.waitForTimeout(400)
  const ratio = await page.evaluate(() => devicePixelRatio)
  // On a 2x screen this step is already past the preview's pixels (and tiles are right to load).
  if (6000 * (await scale(page)) * ratio < 2048) expect(m.tileRequests).toHaveLength(0)

  // 100 %: past the preview. Only full-size tiles on screen (at most 3 x 3 of the 96 at 1280 x 720 with the
  // info panel open, 4 x 3 without), never more than six at a time.
  await settled(m)
  const fromStep = m.tileRequests.length
  await page.keyboard.press('1')
  await expect.poll(() => scale(page)).toBeCloseTo(1, 2)
  await expect.poll(() => m.tileRequests.length).toBeGreaterThan(fromStep)
  await settled(m)
  expect(manifests(m)).toHaveLength(1)
  const atFull = m.tileRequests.slice(fromStep)
  expect(new Set(atFull.map((t) => t.split('/')[0]))).toEqual(new Set(['13']))
  expect(new Set(atFull).size).toBeLessThanOrEqual(12)
  expect(m.tileMaxInflight).toBeLessThanOrEqual(6)
  // The tiles are drawn on the canvas over the preview.
  await expect(dialog.locator('canvas.zoom-tiles')).toBeVisible()

  // Back to fit: no more tiles are asked for, and the canvas goes.
  const before = m.tileRequests.length
  await page.keyboard.press('0')
  await expect.poll(() => scale(page)).toBeCloseTo(fit, 3)
  await page.waitForTimeout(500)
  expect(m.tileRequests.length).toBe(before)
  await expect(dialog.locator('canvas.zoom-tiles')).toBeHidden()
  expect(originals(m)).toHaveLength(0)
  test.info().annotations.push({ type: 'tiles', description: `${new Set(atFull).size} tiles of 96 at 100 %, at most ${m.tileMaxInflight} in flight` })
  console.log(`tiles at 100 %: ${new Set(atFull).size} of 96, ${m.tileRequests.length} requests in all, max in flight ${m.tileMaxInflight}`)
})

test('wheel and double-click zoom, drag pans, and a quick pan aborts tiles that left the screen', async ({ page }) => {
  const m = await library(page)
  m.tileDelayMs = 400
  await page.goto('/')
  await openTile(page, 'DSC_0002').click()
  await expect(stage(page)).toHaveAttribute('data-ready', 'true')
  const box = (await stage(page).boundingBox())!
  const centre = { x: box.x + box.width / 2, y: box.y + box.height / 2 }
  const fit = await scale(page)

  await page.mouse.move(centre.x, centre.y)
  await page.mouse.wheel(0, -400)
  await expect.poll(() => scale(page)).toBeGreaterThan(fit)
  await page.keyboard.press('0')
  await expect.poll(() => scale(page)).toBeCloseTo(fit, 3)

  await page.mouse.dblclick(centre.x, centre.y)
  await expect.poll(() => scale(page)).toBeCloseTo(1, 2)
  await expect(stage(page)).toHaveAttribute('data-zoomed', 'true')
  const transform = () => stage(page).locator('img').evaluate((img) => img.style.transform)
  const at = await transform()
  await expect.poll(() => m.tileRequests.length).toBeGreaterThan(0)
  // Two quick drags across the picture while the first tiles are still on their way.
  for (let i = 0; i < 2; i++) {
    await page.mouse.move(centre.x + 300, centre.y + 200)
    await page.mouse.down()
    await page.mouse.move(centre.x - 300, centre.y - 200, { steps: 4 })
    await page.mouse.up()
    await page.waitForTimeout(150)
  }
  await expect.poll(transform).not.toBe(at)
  await settled(m, 900)
  // Whatever was on screen at each moment, the set stayed small (nothing like the 96 tiles of the level), the
  // tiles that left the screen were aborted, and no more than six were ever in flight.
  expect(new Set(m.tileRequests).size).toBeLessThan(40)
  const stats = async (name: string) => Number(await stage(page).getAttribute(`data-tiles-${name}`))
  expect(await stats('max-inflight')).toBeLessThanOrEqual(6)
  expect(await stats('aborted')).toBeGreaterThan(0)
  expect(originals(m)).toHaveLength(0)
  await page.mouse.dblclick(centre.x, centre.y)
  await expect.poll(() => scale(page)).toBeCloseTo(fit, 3)
})

test('keyboard: arrows step, i toggles the info panel, Escape returns focus to the tile it opened from; axe is clean', async ({ page }) => {
  await library(page)
  await page.goto('/')
  await page.getByRole('gridcell', { name: /^IMG_0003 / }).focus()
  await page.keyboard.press('Enter')
  const dialog = page.getByRole('dialog')
  await expect(dialog).toHaveAccessibleName('IMG_0003')
  // Focus starts on Close, inside the dialog.
  await expect(dialog.getByRole('button', { name: 'Close photo' })).toBeFocused()
  await expect(dialog.getByText('1 / 3')).toBeVisible()

  await page.keyboard.press('ArrowRight')
  await expect(dialog).toHaveAccessibleName('DSC_0002')
  await expect(dialog.locator('[aria-live="polite"]')).toHaveText('DSC_0002, 2 of 3')

  // The info panel is open on a wide screen; `i` closes and reopens it.
  const panel = dialog.getByRole('region', { name: 'Info' })
  await expect(panel).toBeVisible()
  await expect(panel.getByText('Nikon Z 8', { exact: true })).toBeVisible()
  await expect(panel.getByText('f/2.8', { exact: true })).toBeVisible()
  await expect(panel.getByText('6,000 × 4,000 (24.0 MP)')).toBeVisible()
  await expectNoSeriousViolations(page)
  await page.keyboard.press('i')
  await expect(panel).toHaveCount(0)
  await page.keyboard.press('i')
  await expect(panel).toBeVisible()

  await page.keyboard.press('ArrowRight')
  await expect(dialog).toHaveAccessibleName('IMG_0001')
  await page.keyboard.press('Escape')
  await expect(dialog).toHaveCount(0)
  // Back where it was opened from (04-browse-sort-filter.md section 3.5: the originating tile).
  await expect(page.getByRole('gridcell', { name: /^IMG_0003 / })).toBeFocused()
})

test.describe('phone', () => {
  test.use({ viewport: { width: 375, height: 812 } })

  test('the info panel is a bottom sheet and the actions keep their names', async ({ page }) => {
    await library(page)
    await page.goto('/')
    await openTile(page, 'DSC_0002').click()
    const dialog = page.getByRole('dialog', { name: 'DSC_0002' })
    await expect(dialog.getByRole('region', { name: 'Info' })).toHaveCount(0)
    await dialog.getByRole('button', { name: 'Info' }).click()
    const panel = dialog.getByRole('region', { name: 'Info' })
    await expect(panel).toBeVisible()
    const sheet = (await panel.boundingBox())!
    expect(sheet.y).toBeGreaterThan(812 / 3)
    expect(sheet.width).toBeGreaterThan(370)
    await expect(dialog.getByRole('link', { name: 'Download original' })).toBeVisible()
    await expectNoSeriousViolations(page)
    await panel.getByRole('button', { name: 'Close info' }).click()
    await expect(panel).toHaveCount(0)
  })
})
