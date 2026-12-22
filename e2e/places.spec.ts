import { expect as baseExpect, test, type Page } from '@playwright/test'
import { expectNoSeriousViolations } from './a11y'
import { idOf, loaded, makeRow, mockLibrary, type Row } from './libraryMock'
import { mockMap } from './mapMock'
import { FRANCE, GOA, INDIA, located, mockPlaces, PALOLEM, PANAJI, PARIS } from './placesMock'

// Places (OP-046) against the mocked server: the list, the page of a place, the Place filter, names and personal
// places of one's own, and the info panel. The small maps need WebGL, which a headless engine may not have: everything
// here works without it, and the test that draws one is skipped there (the reason is in the report).

const expect = baseExpect.configure({ timeout: 20_000 })
test.describe.configure({ timeout: 120_000 })

const taken = (n: number, iso: string, over: Partial<Row>): Row =>
  makeRow(n, { sortKey: `${iso}T10:00:00.${String(n).padStart(6, '0')}`, takenAt: { local: `${iso}T10:00:00`, tzOffsetMin: 330, source: 'exif' }, ...over })

/** Palolem twice (two visits), Panaji, Paris, one far from anything, two without a location. */
const rows = (): Row[] => [
  taken(1, '2022-12-12', located(PALOLEM)),
  taken(2, '2022-12-13', located(PALOLEM)),
  taken(3, '2024-02-03', located(PALOLEM)),
  taken(4, '2024-02-20', located(PANAJI)),
  taken(5, '2023-06-01', located(PARIS)),
  taken(6, '2021-01-01', located(null)),
  taken(7, '2024-05-01', { location: null }),
  taken(8, '2024-05-02', { location: null }),
]

async function setup(page: Page, library = rows()) {
  const m = await mockLibrary(page, library)
  const map = await mockMap(page, m)
  return { m, map, places: await mockPlaces(page, m) }
}

const noWebGL = (page: Page) =>
  page.addInitScript(() => {
    const original = HTMLCanvasElement.prototype.getContext as (this: HTMLCanvasElement, type: string, ...rest: unknown[]) => unknown
    HTMLCanvasElement.prototype.getContext = function (this: HTMLCanvasElement, type: string, ...rest: unknown[]) {
      return type.startsWith('webgl') ? null : original.call(this, type, ...rest)
    } as typeof HTMLCanvasElement.prototype.getContext
  })

const main = (page: Page) => page.getByRole('main')
const photos = (page: Page) => page.getByRole('button', { name: /^Open IMG_/ })

test('the Places page lists photos without a location first, then countries, regions and cities', async ({ page }) => {
  await noWebGL(page)
  await setup(page)
  await page.goto('/')
  await page.getByRole('navigation', { name: 'Library', exact: true }).getByRole('link', { name: 'Places' }).click()
  await expect(page.getByRole('heading', { level: 1, name: 'Places' })).toBeVisible()
  const links = main(page).locator('a.place-row')
  await expect(links).toHaveText([/^No location.*2 photos/, /^No place name.*1 photo/, /^India.*4 photos/, /^Goa.*4 photos/, /^Palolem.*3 photos/, /^Panaji.*1 photo/, /^France/, /^Île-de-France/, /^Paris/])
  await expect(links.nth(4)).toContainText('Dec 12, 2022 – Feb 3, 2024')
  await expect(page.getByRole('link', { name: 'Place names from GeoNames' })).toBeVisible()
  await expectNoSeriousViolations(page)

  await page.getByRole('button', { name: 'Places in India' }).click()
  await expect(page.getByRole('link', { name: /^Palolem/ })).toHaveCount(0)
  await page.getByRole('searchbox', { name: 'Find a place' }).fill('ile')
  await expect(links).toHaveText([/^No location/, /^No place name/, /^France/, /^Île-de-France/, /^Paris/])
  await page.getByRole('searchbox', { name: 'Find a place' }).fill('')
  await page.getByRole('radio', { name: 'Name' }).click()
  await expect(page).toHaveURL(/\/places\?order=name$/)
  await expect(links.nth(2)).toHaveText(/^France/)

  await links.first().click()
  await expect(page).toHaveURL(/\/\?loc=no$/)
  await expect(photos(page)).toHaveCount(2)
})

test('a place has its header, visits, nearby places and photos in every view; filters work inside it', async ({ page }) => {
  await noWebGL(page)
  await setup(page)
  await page.goto(`/places/${PALOLEM}`)
  await expect(page.getByRole('heading', { level: 1, name: 'Palolem' })).toBeVisible()
  await expect(page.locator('.place-header__facts')).toHaveText(/3 photos\s*Dec 12, 2022 – Feb 3, 2024/)
  await expect(photos(page)).toHaveCount(3)
  await expect(page.getByRole('link', { name: /^Panaji 1 photo · 58 km$/ })).toBeVisible()
  const bar = page.getByRole('toolbar', { name: 'Filters' })
  await expect(bar.getByRole('button', { name: 'Type', exact: true })).toBeVisible()
  await expect(bar.getByRole('button', { name: 'Place', exact: true })).toHaveCount(0)
  await expect(bar.getByRole('button', { name: 'Location', exact: true })).toHaveCount(0)
  await expectNoSeriousViolations(page)

  // A visit is a date filter, and can be taken off again.
  const visit = page.getByRole('button', { name: /^Dec 12\s–\s13, 2022/ })
  await visit.click()
  await expect(page).toHaveURL(/from=2022-12-12&to=2022-12-13/)
  await expect(visit).toHaveAttribute('aria-pressed', 'true')
  await expect(photos(page)).toHaveCount(2)
  await visit.click()
  await expect(photos(page)).toHaveCount(3)

  await page.getByRole('radio', { name: 'List' }).click()
  await expect(page.getByRole('grid', { name: 'Palolem' })).toBeVisible()
  await expect.poll(() => loaded(page)).toBe(3)

  // Up to the region and the country: the same page.
  const crumbs = page.getByRole('navigation', { name: 'Where this place is' })
  await crumbs.getByRole('link', { name: 'Goa' }).click()
  await expect(page.getByRole('heading', { level: 1, name: 'Goa' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Places in Goa' })).toBeVisible()
  await expect.poll(() => loaded(page)).toBe(4)
  await crumbs.getByRole('link', { name: 'India' }).click()
  await expect(page).toHaveURL(new RegExp(`/places/${INDIA}`))
  await expect(page.getByRole('heading', { level: 1, name: 'India' })).toBeVisible()

  await main(page).getByRole('link', { name: 'Show on map' }).click()
  await expect(page).toHaveURL(new RegExp(`/map\\?place=${INDIA}`))
  await expect(page.locator('.map-panel__count')).toHaveText('4 photos in view')

  await page.goto('/places/99')
  await expect(page.getByRole('heading', { name: 'This place does not exist' })).toBeVisible()
})

test('the small map draws the place and leads to the full one', async ({ page, browserName, baseURL }) => {
  const foreign: string[] = []
  page.on('request', (r) => {
    const { origin, protocol } = new URL(r.url())
    if (origin !== new URL(baseURL!).origin && protocol !== 'data:' && protocol !== 'blob:') foreign.push(r.url())
  })
  await page.addInitScript(() => {
    const w = window as unknown as { csp: string[] }
    w.csp = []
    document.addEventListener('securitypolicyviolation', (e) => w.csp.push(`${e.violatedDirective} ${e.blockedURI}`))
  })
  const { map } = await setup(page)
  await page.goto(`/places/${GOA}`)
  const webgl = await page.evaluate(() => {
    const canvas = document.createElement('canvas')
    return !!(canvas.getContext('webgl2') ?? canvas.getContext('webgl'))
  })
  test.skip(!webgl, `headless ${browserName} has no WebGL here; the other tests cover the page without the map`)
  await expect(page.locator('.mini-map canvas')).toBeVisible({ timeout: 60_000 })
  await expect(page.locator('.mini-map').getByRole('link', { name: '© OpenStreetMap contributors' })).toBeVisible({ timeout: 60_000 })
  await expect.poll(() => map.queries.some((q) => q.placeIds?.[0] === GOA)).toBe(true)
  await expectNoSeriousViolations(page)
  expect(foreign).toEqual([])
  expect(await page.evaluate(() => (window as unknown as { csp: string[] }).csp)).toEqual([])
  await page.getByRole('link', { name: 'Open Goa on the map' }).click()
  await expect(page).toHaveURL(new RegExp(`/map\\?place=${GOA}`))
})

test('the Place filter is a tree with counts and a search; it is a chip and in the URL', async ({ page }) => {
  await setup(page)
  await page.goto('/')
  await expect.poll(() => loaded(page)).toBe(8)
  await page.getByRole('toolbar', { name: 'Filters' }).getByRole('button', { name: 'Place', exact: true }).click()
  const panel = page.getByRole('dialog', { name: 'Place' })
  await expect(panel.getByRole('checkbox', { name: /^India\b/ })).toBeVisible()
  await expect(panel.locator('.facet-option', { hasText: 'India' })).toContainText('4')
  await expectNoSeriousViolations(page)
  await panel.getByRole('button', { name: 'Places in India' }).click()
  await panel.getByRole('checkbox', { name: /^Goa\b/ }).check()
  await expect(page).toHaveURL(new RegExp(`place=${GOA}$`))
  await expect.poll(() => loaded(page)).toBe(4)
  await panel.getByRole('searchbox', { name: 'Find a place' }).fill('palo')
  await panel.getByRole('checkbox', { name: /^Palolem\b/ }).check()
  // Palolem narrows Goa down.
  await expect(page).toHaveURL(new RegExp(`place=${PALOLEM}$`))
  await page.keyboard.press('Escape')
  await expect(page.getByRole('group', { name: 'Active filters' })).toContainText('Place: Palolem')
  await expect.poll(() => loaded(page)).toBe(3)

  await page.goto(`/?place=${FRANCE},none`)
  await expect.poll(() => loaded(page)).toBe(3)
  await expect(page.getByRole('group', { name: 'Active filters' })).toContainText('Place: France')
  await expect(page.getByRole('group', { name: 'Active filters' })).toContainText('Place: No location')
})

test('a place can be called something else, and called by its name again', async ({ page }) => {
  await noWebGL(page)
  const { places } = await setup(page)
  await page.goto(`/places/${PALOLEM}`)
  await page.getByRole('button', { name: 'Rename' }).click()
  const dialog = page.getByRole('dialog', { name: 'Rename Palolem' })
  await dialog.getByLabel('Your name for this place').fill('The beach')
  await expectNoSeriousViolations(page)
  await dialog.getByRole('button', { name: 'Save' }).click()
  await expect(page.getByRole('heading', { level: 1, name: 'The beach' })).toBeVisible()
  await expect(page.getByText('Originally Palolem')).toBeVisible()
  expect(places.names.get(PALOLEM)).toBe('The beach')
  await page.getByRole('button', { name: 'Rename' }).click()
  await dialog.getByRole('button', { name: 'Use “Palolem”' }).click()
  await expect(page.getByRole('heading', { level: 1, name: 'Palolem' })).toBeVisible()
  expect(places.names.size).toBe(0)
})

test('a personal place is created, edited and deleted without a map', async ({ page }) => {
  await noWebGL(page)
  const { places } = await setup(page)
  await page.goto('/places')
  await page.getByRole('button', { name: 'New place' }).click()
  const dialog = page.getByRole('dialog', { name: 'New place' })
  await expect(dialog.getByText(/^The map cannot be shown/)).toBeVisible()
  await dialog.getByRole('button', { name: 'Save' }).click()
  await expect(dialog.getByRole('link', { name: 'Enter a name.' })).toBeVisible()
  await expectNoSeriousViolations(page)

  await dialog.getByLabel('Name', { exact: true }).fill('Beach hut')
  const search = dialog.getByRole('combobox', { name: 'Search for a place' })
  await search.fill('palo')
  await expect(dialog.getByRole('option', { name: /^Palolem/ })).toContainText('Goa, India')
  await expectNoSeriousViolations(page)
  // Esc closes the list and leaves the dialog.
  await search.press('Escape')
  await expect(dialog.getByRole('option')).toHaveCount(0)
  await expect(dialog).toBeVisible()
  await search.press('ArrowDown')
  await search.press('ArrowDown')
  await search.press('Enter')
  await expect(dialog.getByLabel('Latitude')).toHaveValue('15.01')
  await expect(dialog.getByLabel('Longitude')).toHaveValue('74.0232')
  await dialog.getByLabel('Radius in metres').fill('500')
  await dialog.getByRole('button', { name: 'Save' }).click()

  await expect(page.getByRole('heading', { level: 1, name: 'Beach hut' })).toBeVisible()
  expect(places.saved[0]).toEqual({ name: 'Beach hut', lat: 15.01, lon: 74.0232, radiusM: 500 })
  await expect(photos(page)).toHaveCount(3)

  await page.getByRole('button', { name: 'Edit', exact: true }).click()
  const edit = page.getByRole('dialog', { name: 'Edit place' })
  await edit.getByLabel('Latitude').fill('48.8534, 2.3488')
  await expect(edit.getByLabel('Longitude')).toHaveValue('2.3488')
  await edit.getByRole('button', { name: 'Save' }).click()
  await expect(photos(page)).toHaveCount(1)

  await page.getByRole('button', { name: 'Delete place' }).click()
  await page.getByRole('dialog', { name: 'Delete “Beach hut”?' }).getByRole('button', { name: 'Delete place' }).click()
  await expect(page).toHaveURL(/\/places$/)
  await expect(page.getByText('Deleted Beach hut.')).toBeVisible()
  expect(places.personal).toHaveLength(0)
})

test('a pin on the map gives the position of a personal place', async ({ page, browserName }) => {
  await setup(page)
  await page.goto('/places')
  const webgl = await page.evaluate(() => {
    const canvas = document.createElement('canvas')
    return !!(canvas.getContext('webgl2') ?? canvas.getContext('webgl'))
  })
  test.skip(!webgl, `headless ${browserName} has no WebGL here; the test without a map covers the dialog`)
  await page.getByRole('button', { name: 'New place' }).click()
  const dialog = page.getByRole('dialog', { name: 'New place' })
  await dialog.getByLabel('Latitude').fill('10')
  await dialog.getByLabel('Longitude').fill('20')
  await expect(dialog.locator('.maplibregl-marker')).toBeVisible({ timeout: 60_000 })
  const canvas = dialog.locator('.pick-map canvas')
  const box = (await canvas.boundingBox())!
  await canvas.click({ position: { x: box.width / 4, y: box.height / 4 } })
  await expect(dialog.getByLabel('Latitude')).not.toHaveValue('10')
  await expect(dialog.getByLabel('Longitude')).not.toHaveValue('20')
  await expectNoSeriousViolations(page)
})

test('the info panel names the place and leads to its page', async ({ page }) => {
  await noWebGL(page)
  await setup(page)
  await page.goto(`/photos?open=${idOf(3)}`)
  const viewer = page.getByRole('dialog')
  const info = viewer.getByRole('region', { name: 'Info' })
  await expect(viewer).toBeVisible()
  if (!(await info.isVisible())) await viewer.getByRole('button', { name: 'Info' }).click()
  await expect(info.getByRole('link', { name: 'Goa' })).toBeVisible()
  await expect(info.getByRole('link', { name: 'Place names from GeoNames' })).toBeVisible()
  await info.getByRole('link', { name: 'Palolem' }).click()
  await expect(page).toHaveURL(new RegExp(`/places/${PALOLEM}$`))
  await expect(viewer).toHaveCount(0)
  await expect(page.getByRole('heading', { level: 1, name: 'Palolem' })).toBeVisible()
})
