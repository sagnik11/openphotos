import { expect as baseExpect, test, type Page } from '@playwright/test'
import { expectNoSeriousViolations } from './a11y'
import { idOf, loaded, makeRow, mockLibrary, type Row } from './libraryMock'
import { mockMap } from './mapMock'
import { located, mockPlaces, PALOLEM, PARIS } from './placesMock'
import { mockSharing } from './sharingMock'

// "Set location" (OP-047) against the mocked server: the "No location" view with a suggestion per day, the dialog from
// the selection and the info panel, removing and resetting. The map in the dialog needs WebGL, which a headless engine
// may not have: everything is done without it here, and the test that uses the pin is skipped there.

const expect = baseExpect.configure({ timeout: 20_000 })
test.describe.configure({ timeout: 120_000 })

const taken = (n: number, local: string, over: Partial<Row> = {}): Row =>
  makeRow(n, { sortKey: `${local}.${String(n).padStart(6, '0')}`, takenAt: { local, tzOffsetMin: 330, source: 'exif' }, location: null, ...over })

/** Feb 3: two without a location and Palolem around them. Feb 2: one, and photos in two places. Feb 1: one alone. */
const rows = (): Row[] => [
  taken(1, '2024-02-03T10:00:00', located(PALOLEM)),
  taken(2, '2024-02-03T10:14:00'),
  taken(3, '2024-02-03T18:00:00'),
  taken(4, '2024-02-02T08:00:00', located(PALOLEM)),
  taken(5, '2024-02-02T20:00:00', located(PARIS)),
  taken(6, '2024-02-02T12:00:00'),
  taken(7, '2024-02-01T12:00:00'),
]

async function setup(page: Page, library = rows()) {
  const m = await mockLibrary(page, library)
  await mockMap(page, m)
  return { m, places: await mockPlaces(page, m) }
}

const noWebGL = (page: Page) =>
  page.addInitScript(() => {
    const original = HTMLCanvasElement.prototype.getContext as (this: HTMLCanvasElement, type: string, ...rest: unknown[]) => unknown
    HTMLCanvasElement.prototype.getContext = function (this: HTMLCanvasElement, type: string, ...rest: unknown[]) {
      return type.startsWith('webgl') ? null : original.call(this, type, ...rest)
    } as typeof HTMLCanvasElement.prototype.getContext
  })

const FEB_3 = 'Sat, Feb 3, 2024'
const use = (page: Page) => page.getByRole('button', { name: /^Use / })
const choose = (page: Page) => page.getByRole('button', { name: /^Set location for / })

test('photos without a location are listed by day, and a day takes its suggestion with one click', async ({ page }) => {
  await noWebGL(page)
  const { m, places } = await setup(page)
  await page.goto('/?loc=no')
  await expect.poll(() => loaded(page)).toBe(4)
  await expect(choose(page)).toHaveCount(3)
  // Only the day whose other photos are all around one place has a suggestion. Nothing is set by looking.
  await expect(use(page)).toHaveCount(1)
  const palolem = page.getByRole('button', { name: `Use Palolem, Goa, India for the 2 photos of ${FEB_3}` })
  await expect(palolem).toBeVisible()
  await expectNoSeriousViolations(page)
  expect(places.located).toEqual([])

  await palolem.focus()
  await page.keyboard.press('Enter')
  await expect(page.getByText('Set the location of 2 photos to Palolem, Goa, India')).toBeVisible()
  await expect.poll(() => loaded(page)).toBe(2)
  expect(places.located).toEqual([{ ids: [idOf(3), idOf(2)], edit: { mode: 'set', lat: 15.01, lon: 74.0232 } }])
  expect(m.rows.find((r) => r.id === idOf(2))!.placeId).toBe(PALOLEM)
  // The keyboard goes on with the next day.
  await expect(page.getByRole('button', { name: /^Set location for the photo of Fri, Feb 2, 2024/ })).toBeFocused()

  await page.getByRole('button', { name: 'Undo' }).click()
  await expect(page.getByText('2 photos have no location again')).toBeVisible()
  await expect.poll(() => loaded(page)).toBe(4)
  await expect(palolem).toBeVisible()
})

test('a day without a suggestion is set by hand; other lists have no such buttons', async ({ page }) => {
  await noWebGL(page)
  const { places } = await setup(page)
  await page.goto('/?loc=no')
  await page.getByRole('button', { name: /^Set location for the photo of Thu, Feb 1, 2024/ }).click()
  const dialog = page.getByRole('dialog', { name: 'Set location' })
  await expect(dialog.getByText(/^The map cannot be shown/)).toBeVisible()
  await expect(dialog.getByRole('heading', { name: 'Same as…' })).toHaveCount(0)
  await expectNoSeriousViolations(page)
  await dialog.getByRole('combobox', { name: 'Search for a place' }).fill('par')
  await dialog.getByRole('option', { name: /^Paris/ }).click()
  await expect(dialog.getByLabel('Latitude')).toHaveValue('48.8534')
  await dialog.getByRole('button', { name: 'Set location' }).click()
  await expect(dialog).toHaveCount(0)
  await expect(page.getByText('Set the location of 1 photo to Paris, Île-de-France, France')).toBeVisible()
  expect(places.located[0]!.ids).toEqual([idOf(7)])
  await expect.poll(() => loaded(page)).toBe(3)

  // Grouped by month, and in the whole library, the headers are as ever.
  await page.getByRole('radio', { name: 'Month' }).click()
  await expect(choose(page)).toHaveCount(0)
  await page.goto('/')
  await expect.poll(() => loaded(page)).toBe(7)
  await expect(choose(page)).toHaveCount(0)
})

test('the selection takes the place of a photo of the same time, with the L key', async ({ page }) => {
  await noWebGL(page)
  const { places } = await setup(page)
  await page.goto('/')
  await expect.poll(() => loaded(page)).toBe(7)
  await page.keyboard.press('l') // nothing selected
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await page.locator(`[data-id="${idOf(2)}"]`).focus()
  await page.keyboard.press('Space')
  await page.locator(`[data-id="${idOf(7)}"]`).focus()
  await page.keyboard.press('Space')
  await expect(page.getByRole('toolbar', { name: 'Selection actions' }).getByRole('button', { name: 'Set location' })).toBeVisible()
  await page.keyboard.press('l')
  const dialog = page.getByRole('dialog', { name: 'Set location of 2 photos' })
  const same = dialog.getByRole('group', { name: 'Same as…' }).getByRole('button', { name: /^Palolem, Goa, India/ })
  await expect(same).toContainText('Taken 14 minutes before these photos')
  await same.click()
  await expect(same).toHaveAttribute('aria-pressed', 'true')
  await expect(dialog.getByLabel('Longitude')).toHaveValue('74.0232')
  await expectNoSeriousViolations(page)
  expect(places.located).toEqual([])
  await dialog.getByRole('button', { name: 'Set location' }).click()
  await expect(page.getByText('Set the location of 2 photos to Palolem, Goa, India')).toBeVisible()
  await expect(page.getByRole('toolbar', { name: 'Selection actions' })).toHaveCount(0)
  expect(places.located[0]!.ids.toSorted()).toEqual([idOf(2), idOf(7)])
})

test('the info panel says whose the location is; it can be changed, removed and reset', async ({ page }) => {
  await noWebGL(page)
  const { places } = await setup(page)
  await page.goto(`/photos?open=${idOf(1)}`)
  const viewer = page.getByRole('dialog').first()
  const info = viewer.getByRole('region', { name: 'Info' })
  await expect(viewer).toBeVisible()
  if (!(await info.isVisible())) await viewer.getByRole('button', { name: 'Info' }).click()
  await expect(info.getByRole('link', { name: 'Palolem' })).toBeVisible()
  await expect(info.getByText('Location set by you')).toHaveCount(0)

  await info.getByRole('button', { name: 'Set location' }).click()
  const dialog = page.getByRole('dialog', { name: 'Set location' })
  await expect(dialog.getByLabel('Latitude')).toHaveValue('15.01')
  await expect(dialog.getByRole('button', { name: 'Reset to original' })).toHaveCount(0)
  await dialog.getByLabel('Latitude').fill('48.8534, 2.3488')
  await dialog.getByRole('button', { name: 'Set location' }).click()
  await expect(info.getByRole('link', { name: 'Paris' })).toBeVisible()
  await expect(info.getByText('Location set by you')).toBeVisible()
  await expect(info.getByText('In the file: 15.01000° N, 74.02320° E')).toBeVisible()
  await expectNoSeriousViolations(page)

  await page.keyboard.press('l')
  await dialog.getByRole('button', { name: 'Remove location' }).click()
  await expect(info.getByText('Removed by you')).toBeVisible()
  await expect(info.getByRole('link', { name: 'Paris' })).toHaveCount(0)

  await info.getByRole('button', { name: 'Set location' }).click()
  await dialog.getByRole('button', { name: 'Reset to original' }).click()
  await expect(info.getByRole('link', { name: 'Palolem' })).toBeVisible()
  await expect(info.getByText('Location set by you')).toHaveCount(0)
  expect(places.located.map((l) => l.edit.mode)).toEqual(['set', 'remove', 'reset'])
})

test('another person’s photo offers no location, and no way to set one', async ({ page }) => {
  await noWebGL(page)
  const { m, places } = await setup(page)
  const sharing = await mockSharing(page, m)
  const theirs = makeRow(90, { id: idOf(90, 'o'), fileName: 'BOB_1.jpg', mine: false, ownerName: 'Bob', location: null })
  sharing.sharedWithMe.push({ id: 'sh1', name: 'Goa', ownerName: 'Bob', role: 'contributor', rows: [theirs] })
  await page.goto(`/shared/sh1?open=${theirs.id}`)
  const viewer = page.getByRole('dialog').first()
  const info = viewer.getByRole('region', { name: 'Info' })
  await expect(viewer).toBeVisible()
  if (!(await info.isVisible())) await viewer.getByRole('button', { name: 'Info' }).click()
  await expect(info.getByText('Bob', { exact: true })).toBeVisible()
  await expect(info.getByText('Location', { exact: true })).toHaveCount(0)
  await expect(info.getByRole('button', { name: 'Set location' })).toHaveCount(0)
  await page.keyboard.press('l')
  await expect(page.getByRole('dialog', { name: 'Set location' })).toHaveCount(0)
  expect(places.located).toEqual([])
})

test('on a phone the buttons of a day have a line of their own', async ({ page }) => {
  await noWebGL(page)
  await setup(page)
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/?loc=no')
  await expect(use(page)).toHaveCount(1)
  const header = page.locator('.timeline-header').first()
  const box = (await header.boundingBox())!
  const date = (await header.locator('.timeline-header__date').boundingBox())!
  const button = (await use(page).boundingBox())!
  expect(button.y).toBeGreaterThanOrEqual(date.y + date.height)
  expect(button.y + button.height).toBeLessThanOrEqual(box.y + box.height + 1)
  // Rounded: Firefox reports 43.99997 for 44px at a fractional position.
  expect(Math.round(button.height)).toBeGreaterThanOrEqual(44)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
  await expectNoSeriousViolations(page)
})

test('a pin on the map gives the position', async ({ page, browserName }) => {
  const { places } = await setup(page)
  await page.goto('/?loc=no')
  const webgl = await page.evaluate(() => {
    const canvas = document.createElement('canvas')
    return !!(canvas.getContext('webgl2') ?? canvas.getContext('webgl'))
  })
  test.skip(!webgl, `headless ${browserName} has no WebGL here; the other tests cover the dialog without the map`)
  await page.getByRole('button', { name: /^Set location for the photo of Thu, Feb 1, 2024/ }).click()
  const dialog = page.getByRole('dialog', { name: 'Set location' })
  const canvas = dialog.locator('.pick-map canvas')
  await expect(canvas).toBeVisible({ timeout: 60_000 })
  await expect(dialog.getByRole('link', { name: '© OpenStreetMap contributors' })).toBeVisible({ timeout: 60_000 })
  await canvas.click({ position: { x: 100, y: 100 } })
  await expect(dialog.getByLabel('Latitude')).not.toHaveValue('')
  await dialog.getByRole('button', { name: 'Set location' }).click()
  await expect(page.getByText(/^Set the location of 1 photo/)).toBeVisible()
  expect(places.located[0]!.edit.mode).toBe('set')
})
