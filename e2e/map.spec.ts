import { expect as baseExpect, test, type Page } from '@playwright/test'
import { expectNoSeriousViolations } from './a11y'
import { idOf, makeRow, mockLibrary, type Row } from './libraryMock'
import { mockMap } from './mapMock'
import { mockSharing } from './sharingMock'

// The map (OP-045) against the mocked server, drawing the world archive the server ships. The map itself needs WebGL,
// which a headless engine may not have: those tests are skipped there (the reason is in the report), and the list that
// stands in for the map is tested in every engine by turning WebGL off.

const expect = baseExpect.configure({ timeout: 45_000 })
// Headless engines draw WebGL in software, a frame at a time: generous limits.
test.describe.configure({ timeout: 180_000 })

const at = (lat: number, lon: number) => ({ location: { lat, lon }, hasLocation: true })
/** 1 to 4 around Paris, 5 in Sydney (the newest with a place), 6 to 8 without a location. */
const rows = (): Row[] => [
  makeRow(1, at(48.8, 2.2)),
  makeRow(2, { ...at(48.8, 2.45), isRaw: true }),
  makeRow(3, at(48.9, 2.2)),
  makeRow(4, at(48.9, 2.45)),
  makeRow(5, at(-33.8568, 151.2153)),
  makeRow(6, { location: null }),
  makeRow(7, { location: null }),
  makeRow(8, { location: null }),
]

async function setup(page: Page, library = rows()) {
  const m = await mockLibrary(page, library)
  return { m, map: await mockMap(page, m) }
}

/** Skips the test when this engine cannot draw the map here. */
async function needsWebGL(page: Page, browserName: string) {
  const ok = await page.evaluate(() => {
    const canvas = document.createElement('canvas')
    return !!(canvas.getContext('webgl2') ?? canvas.getContext('webgl'))
  })
  test.skip(!ok, `headless ${browserName} has no WebGL here; the fallback tests cover it`)
}

const markers = (page: Page) => page.locator('.map-marker')
const cluster = (page: Page, n: number) => page.locator('.map-marker--cluster').filter({ hasText: new RegExp(`^${n}$`) })
const list = (page: Page) => page.getByRole('list', { name: 'Photos in view' })
const inView = (page: Page, text: string) => expect(page.locator('.map-panel__count')).toHaveText(text)

test('photos show as clusters and thumbnails; a cluster zooms in; nothing leaves this origin or breaks the CSP', async ({ page, baseURL, browserName }) => {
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
  await page.goto('/map')
  await needsWebGL(page, browserName)
  await expect(page.getByRole('navigation', { name: 'Library', exact: true }).getByRole('link', { name: 'Map' })).toHaveAttribute('aria-current', 'page')

  // The first view fits every photo: Paris as one cluster, Sydney as a thumbnail.
  await expect(cluster(page, 4)).toBeVisible()
  await expect(cluster(page, 4)).toHaveAccessibleName('4 photos here. Zoom in')
  await expect(page.locator('.map-marker--photo')).toHaveCount(1)
  await expect(page.locator('.map-marker--photo img.is-loaded')).toBeVisible()
  await inView(page, '5 photos in view')
  await expect(page.getByRole('link', { name: '© OpenStreetMap contributors' })).toBeVisible()

  // The tiles came in ranges of the archive.
  await expect.poll(() => map.ranges.length).toBeGreaterThan(1)
  expect(map.ranges.every((r) => r.status === 206)).toBe(true)

  await cluster(page, 4).click()
  await inView(page, '4 photos in view')
  await expect(page.getByRole('status').filter({ hasText: '4 photos in view' })).toHaveCount(1)
  await expect.poll(() => markers(page).count()).toBeGreaterThan(1)
  await expect(list(page).getByRole('button')).toHaveCount(4)
  // Everything was known from the first fetch, so moving the map asked for nothing more.
  expect(map.queries).toHaveLength(1)
  await expect(page).toHaveURL(/ll=48\.\d+%2C2\.\d+&z=/)

  expect(foreign).toEqual([])
  expect(await page.evaluate(() => (window as unknown as { csp: string[] }).csp)).toEqual([])
})

test('a photo opens the viewer, which steps through the photos in view', async ({ page, browserName }) => {
  await setup(page)
  await page.goto('/map?ll=48.85,2.325&z=10')
  await needsWebGL(page, browserName)
  await inView(page, '4 photos in view')
  await page.getByRole('button', { name: /^Open IMG_0004/ }).and(page.locator('.map-marker')).click()
  const viewer = page.getByRole('dialog')
  await expect(viewer).toHaveAccessibleName('IMG_0004')
  // The newest in view is first; Sydney's photo, newer but not in view, is not in the row.
  await page.keyboard.press('ArrowLeft')
  await expect(viewer).toHaveAccessibleName('IMG_0004')
  await page.keyboard.press('ArrowRight')
  await expect(viewer).toHaveAccessibleName('IMG_0003')
  await page.keyboard.press('End')
  await expect(viewer).toHaveAccessibleName('IMG_0001')
  await page.keyboard.press('Escape')
  await expect(viewer).toHaveCount(0)
  await expect(page).toHaveURL(/\/map\?ll=48\.85(,|%2C)2\.325&z=10$/)
})

test('the keyboard pans and zooms the map, and reaches markers and the list', async ({ page, browserName }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await setup(page)
  await page.goto('/map?ll=48.85,2.325&z=9')
  await needsWebGL(page, browserName)
  await inView(page, '4 photos in view')
  const canvas = page.getByRole('region', { name: /^Map of your photos/ })
  await canvas.focus()
  await page.keyboard.press('=')
  await expect(page).toHaveURL(/z=10(&|$)/)
  await page.keyboard.press('ArrowRight')
  await expect(page).not.toHaveURL(/(,|%2C)2\.325/)
  const skip = page.getByRole('button', { name: 'Skip to the photos in view' })
  await skip.focus()
  await page.keyboard.press('Enter')
  await expect(page.getByRole('region', { name: 'In view' })).toBeFocused()
  await expectNoSeriousViolations(page)
})

test('a big library is fetched by area, across the antimeridian, with the exact count', async ({ page, browserName }) => {
  // 1200 photos in Europe (more than one view fetches) and two either side of 180°, older than all of those.
  const many = Array.from({ length: 1200 }, (_, i) => makeRow(i + 10, at(40 + (i % 40) * 0.25, (i % 30) * 0.5)))
  const { map } = await setup(page, [makeRow(1, at(-18, 178.5)), makeRow(2, at(-16, -179)), ...many])
  await page.goto('/map?ll=-17,179.8&z=6')
  await needsWebGL(page, browserName)
  await inView(page, '2 photos in view')
  await expect(page.locator('.map-marker--photo')).toHaveCount(2)
  const box = map.queries.find((q) => q.bbox)!.bbox!
  expect(box.west).toBeGreaterThan(box.east)

  await page.goto('/map?ll=45,7&z=3')
  await inView(page, '1,200 photos in view')
  await expect(page.getByText('1,080 more photos in view. Zoom in to list them.')).toBeVisible()
})

test('photos without a location are counted, and the link shows them with the Location filter', async ({ page }) => {
  await setup(page)
  await page.goto('/map')
  await page.getByRole('link', { name: '3 photos have no location' }).click()
  await expect(page).toHaveURL(/\/\?loc=no$/)
  await expect(page.getByText('Location: No location')).toBeVisible()
  await expect(page.getByRole('button', { name: /^Open IMG_/ })).toHaveCount(3)
})

test('the map follows the filters: from the timeline, in its own filter bar, and back', async ({ page }) => {
  const { map } = await setup(page)
  await page.goto('/?type=raw&sort=name-asc')
  await page.getByRole('navigation', { name: 'Library', exact: true }).getByRole('link', { name: 'Map' }).click()
  await expect(page).toHaveURL(/\/map\?type=raw/)
  await inView(page, '1 photo in view')
  expect(map.queries.every((q) => q.kinds?.join() === 'raw' && q.hasLocation === true)).toBe(true)
  const bar = page.getByRole('toolbar', { name: 'Filters' })
  await expect(bar.getByRole('button', { name: 'Location' })).toHaveCount(0)
  await expectNoSeriousViolations(page)

  await page.getByRole('button', { name: 'Clear all' }).click()
  await expect(page).not.toHaveURL(/type=/)
  await expect.poll(() => map.queries.at(-1)!.kinds).toBeUndefined()
  await expect(page.getByRole('link', { name: '3 photos have no location' })).toBeVisible()

  await page.goto('/map?type=video')
  await expect(page.getByRole('heading', { name: 'No photos match these filters' })).toBeVisible()
})

test('without WebGL the photos are listed, and MapLibre is not downloaded', async ({ page }) => {
  const scripts: string[] = []
  page.on('request', (r) => scripts.push(r.url()))
  await page.addInitScript(() => {
    const original = HTMLCanvasElement.prototype.getContext as (this: HTMLCanvasElement, type: string, ...rest: unknown[]) => unknown
    HTMLCanvasElement.prototype.getContext = function (this: HTMLCanvasElement, type: string, ...rest: unknown[]) {
      return type.startsWith('webgl') ? null : original.call(this, type, ...rest)
    } as typeof HTMLCanvasElement.prototype.getContext
  })
  await setup(page)
  await page.goto('/map')
  await expect(page.getByText(/^This browser cannot draw the map/)).toBeVisible()
  await expect(list(page).getByRole('button')).toHaveCount(5)
  await list(page).getByRole('button', { name: /^Open IMG_0005/ }).focus()
  await page.keyboard.press('ArrowRight')
  await page.keyboard.press('Enter')
  await expect(page.getByRole('dialog')).toHaveAccessibleName('IMG_0004')
  await page.keyboard.press('Escape')
  await expectNoSeriousViolations(page)
  expect(scripts.filter((url) => /MapCanvas|maplibre/.test(url))).toEqual([])
})

test('a style that does not load leaves the list', async ({ page, browserName }) => {
  const { map } = await setup(page)
  map.brokenStyle = true
  await page.goto('/map')
  await needsWebGL(page, browserName)
  await expect(page.getByText(/^The map could not be drawn/)).toBeVisible()
  await expect(list(page).getByRole('button')).toHaveCount(5)
})

test('a library with no geotagged photo says so', async ({ page }) => {
  await setup(page, [makeRow(1), makeRow(2)])
  await page.goto('/map')
  await expect(page.getByRole('heading', { name: 'No photos with a location yet' })).toBeVisible()
  await expect(page.getByRole('link', { name: '2 photos have no location' })).toBeVisible()
  await expectNoSeriousViolations(page)
})

test('an album has its own map', async ({ page }) => {
  const { m, map } = await setup(page)
  m.albums.push({ id: 'al1', name: 'Goa', members: new Set([idOf(1), idOf(2), idOf(6)]) })
  await page.goto('/albums/al1')
  await page.getByRole('main').getByRole('link', { name: 'Map' }).click()
  await expect(page.getByRole('heading', { level: 1, name: 'Goa' })).toBeVisible()
  await inView(page, '2 photos in view')
  await expect(page.getByRole('link', { name: '1 photo has no location' })).toBeVisible()
  expect(map.queries.every((q) => q.albumIds?.[0] === 'al1')).toBe(true)
  await page.getByRole('link', { name: 'Back to the album' }).click()
  await expect(page).toHaveURL(/\/albums\/al1$/)
})

test('the map of a shared album does not claim that other people’s photos have no location', async ({ page }) => {
  const m = await mockLibrary(page, [makeRow(1, { location: null })])
  const sharing = await mockSharing(page, m)
  const theirs = (n: number, over: Partial<Row> = {}) => makeRow(n, { location: null, mine: false, ownerName: 'Olive', ...over })
  const album = { id: 'sh1', name: 'Wedding', ownerName: 'Olive', role: 'viewer' as const, rows: [theirs(11), theirs(12)] }
  sharing.sharedWithMe.push(album)
  await mockMap(page, m)
  await page.goto('/shared/sh1/map')
  await expect(page.getByRole('link', { name: '2 photos are not on the map: no location, or not shared with you' })).toBeVisible()
  await expect(page.getByText('None of the photos here has a location, or the people who added them don’t share it.')).toBeVisible()
  await expectNoSeriousViolations(page)

  // Olive includes locations: her photo is on the map, and its info panel leads there.
  album.rows = [theirs(11, at(48.8, 2.2)), theirs(12)]
  const versailles = { id: '1', kind: 'city', name: 'Versailles', customName: null, countryCode: 'FR', region: null, country: { id: '2', name: 'France', customName: null }, lat: 48.8, lon: 2.13, radiusM: null }
  m.details.set(idOf(11), { metadata: { latitude: 48.8, longitude: 2.2 }, place: versailles, personalPlaces: [] })
  await page.goto('/shared/sh1/map')
  await expect(page.getByRole('link', { name: '1 photo is not on the map: no location, or not shared with you' })).toBeVisible()
  await expect(page.locator('.map-panel__count')).toHaveText('1 photo in view')
  await page.goto(`/shared/sh1?open=${idOf(11)}`)
  await expect(page.getByRole('link', { name: 'Show on map' })).toHaveAttribute('href', /^\/shared\/sh1\/map\?ll=48\.8/)
  // The place is named but not a link: its page has the user's own photos only.
  const info = page.getByRole('region', { name: 'Info' })
  await expect(info.getByText('Versailles')).toBeVisible()
  await expect(info.getByRole('link', { name: 'Versailles' })).toHaveCount(0)
})

test('the info panel of a photo with a position leads to its place on the map', async ({ page }) => {
  const { m } = await setup(page)
  m.details.set(idOf(5), { metadata: { latitude: -33.8568, longitude: 151.2153 } })
  await page.goto(`/photos?open=${idOf(5)}`)
  const viewer = page.getByRole('dialog')
  const info = viewer.getByRole('region', { name: 'Info' })
  await expect(viewer).toBeVisible()
  if (!(await info.isVisible())) await viewer.getByRole('button', { name: 'Info' }).click()
  await info.getByRole('link', { name: 'Show on map' }).click()
  await expect(page).toHaveURL(/\/map\?ll=-33\.8568(,|%2C)151\.2153&z=12$/)
  await expect(viewer).toHaveCount(0)
  await expect(page.getByRole('heading', { level: 1, name: 'Map' })).toBeVisible()
})
