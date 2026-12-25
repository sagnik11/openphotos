import { expect as baseExpect, test, type Page } from '@playwright/test'
import { expectNoSeriousViolations } from './a11y'
import { idOf, loaded, makeRow, mockLibrary, tiles } from './libraryMock'
import { json, mockMl } from './mlMock'

// Search by description, "More like this", the notice and the Account section against a mocked server
// (docs/design/search-and-people.md).

const expect = baseExpect.configure({ timeout: 15_000 })

/** Twelve photos, one a day; 3, 7 and 9 are favorites. */
const rows = () =>
  Array.from({ length: 12 }, (_, i) =>
    makeRow(i + 1, { sortKey: `2024-03-${String(i + 1).padStart(2, '0')}T10:00:00.000000`, favorite: [3, 7, 9].includes(i + 1), ...(i === 4 && { fileName: 'beach-house.jpg' }) }),
  )

async function start(page: Page, options: Parameters<typeof mockMl>[2] = {}) {
  const library = await mockLibrary(page, rows(), { role: options.owner === false ? 'member' : 'owner' })
  const ml = await mockMl(page, library, options)
  ml.shows.set(idOf(3), ['beach', 'dog'])
  ml.shows.set(idOf(7), ['beach'])
  ml.shows.set(idOf(9), ['snow', 'beach'])
  ml.shows.set(idOf(11), ['snow'])
  return { library, ml }
}

const box = (page: Page) => page.getByRole('textbox', { name: 'Search photos' })
const group = (page: Page, name: string) => page.getByRole('rowheader', { name })
const names = (page: Page) => tiles(page).evaluateAll((all) => all.map((el) => el.getAttribute('aria-label') ?? ''))
const describable = (page: Page) => expect(box(page)).toHaveAttribute('placeholder', /dog on a beach/)
const notice = (page: Page) => page.getByRole('region', { name: /what is in your photos|People in your photos/ })

test('finds photos by name while typing and by description on Enter, best first', async ({ page }) => {
  const { ml } = await start(page)
  const outside: string[] = []
  page.on('request', (r) => outside.push(r.url()))
  await page.goto('/')
  await describable(page)
  await box(page).fill('beach')
  await expect.poll(() => loaded(page)).toBe(1) // the name, at once
  expect(ml.searches).toHaveLength(0)
  await box(page).press('Enter')
  await expect(group(page, 'Best matches')).toBeVisible()
  await expect(group(page, 'Weaker matches')).toBeVisible()
  await expect.poll(() => loaded(page)).toBe(4)
  await expect(tiles(page).first()).toHaveAccessibleName(/beach-house/)
  expect(ml.searches).toEqual([{ text: 'beach', filter: {}, limit: 200 }])
  // Nothing to put in order: they are in it.
  await expect(page.getByRole('button', { name: /^Sort/ })).toHaveCount(0)
  await expectNoSeriousViolations(page)

  // The filters still work.
  await page.goto('/favorites?q=beach')
  await expect.poll(() => loaded(page)).toBe(3)
  expect(ml.searches.at(-1)).toEqual({ text: 'beach', filter: { favorite: true }, limit: 200 })
  // The words go to the server in the body of the search only.
  expect(outside.filter((url) => url.includes('/api/search')).every((url) => !url.includes('beach'))).toBe(true)
})

test('a pause is enough, and an answer that comes too late is not shown', async ({ page }) => {
  const { ml } = await start(page)
  let release = () => {}
  ml.hold = (body) => (body.text === 'beach' ? new Promise((resolve) => (release = resolve)) : undefined)
  await page.goto('/')
  await describable(page)
  await box(page).pressSequentially('beach', { delay: 20 })
  await expect.poll(() => ml.searches.length).toBe(1)
  await expect(page.getByText('Looking through your photos…').first()).toBeVisible()
  await box(page).fill('snow')
  await expect(group(page, 'Best matches')).toBeVisible()
  await expect.poll(() => loaded(page)).toBe(2)
  release()
  await page.waitForTimeout(300)
  expect(await loaded(page)).toBe(2)
  expect(ml.searches.map((s) => s.text)).toEqual(['beach', 'snow'])
})

test('back and reload keep the search', async ({ page }) => {
  const { ml } = await start(page)
  await page.goto('/')
  await describable(page)
  await box(page).fill('snow')
  await box(page).press('Enter')
  await expect.poll(() => loaded(page)).toBe(2)
  await page.reload()
  await expect(group(page, 'Best matches')).toBeVisible()
  await expect(box(page)).toHaveValue('snow')
  await expect.poll(() => loaded(page)).toBe(2)
  const asked = ml.searches.length

  await page.getByRole('link', { name: 'Albums' }).first().click()
  await expect(page.getByRole('heading', { level: 1, name: 'Albums' })).toBeVisible()
  await page.goBack()
  await expect(group(page, 'Best matches')).toBeVisible()
  await expect.poll(() => loaded(page)).toBe(2)
  expect(ml.searches).toHaveLength(asked) // what it found is still there

  await page.getByRole('button', { name: 'Remove Search: snow' }).click()
  await expect.poll(() => loaded(page)).toBe(12)
})

test('says how far the server is, and offers to search again', async ({ page }) => {
  const { ml } = await start(page, { search: { state: 'indexing', done: 4, total: 12 } })
  await page.goto('/?q=snow')
  await expect(page.getByText('Still looking at your photos: 4 of 12.')).toBeVisible()
  // The server is not ready for more than names.
  ml.ready = false
  await box(page).fill('beach')
  await box(page).press('Enter')
  await expect(page.getByText('So far only names match.')).toBeVisible()
  await expect.poll(() => loaded(page)).toBe(1)
  ml.ready = true
  await page.getByRole('button', { name: 'Search again' }).click()
  await expect.poll(() => loaded(page)).toBe(4)
})

test('a search that fails keeps the names and can be tried again', async ({ page }) => {
  const { ml } = await start(page)
  await page.goto('/')
  await describable(page)
  ml.failSearch = 503
  await box(page).fill('beach')
  await box(page).press('Enter')
  await expect(page.getByText('Only names were searched')).toBeVisible()
  await expect.poll(() => loaded(page)).toBe(1)
  await page.getByRole('button', { name: 'Try again' }).click()
  await expect.poll(() => loaded(page)).toBe(4)

  await box(page).fill('volcano')
  await box(page).press('Enter')
  await expect(page.getByRole('heading', { name: 'Nothing found' })).toBeVisible()
  await page.locator('main').getByRole('button', { name: 'Clear search' }).last().click()
  await expect.poll(() => loaded(page)).toBe(12)
})

test('too many searches: it waits as long as the server says and goes on by itself', async ({ page }) => {
  const { ml } = await start(page)
  await page.goto('/')
  await describable(page)
  ml.failSearch = 429
  await box(page).fill('beach')
  await box(page).press('Enter')
  await expect.poll(() => ml.searches.length).toBe(1)
  await expect.poll(() => loaded(page)).toBe(1) // the name meanwhile
  await expect(page.getByRole('button', { name: 'Try again' })).toHaveCount(0)
  await expect.poll(() => loaded(page)).toBe(4)
  expect(ml.searches).toHaveLength(2)
})

test('a search that was turned off meanwhile leaves the names, and is not asked again', async ({ page }) => {
  const { ml } = await start(page)
  await page.goto('/')
  await describable(page)
  ml.failSearch = 404
  await box(page).fill('beach')
  await box(page).press('Enter')
  await expect(box(page)).not.toHaveAttribute('placeholder', /dog on a beach/)
  await expect.poll(() => loaded(page)).toBe(1)
  await box(page).fill('house')
  await box(page).press('Enter')
  await page.waitForTimeout(1_200)
  expect(ml.searches).toHaveLength(1)
  await expect(page.getByRole('button', { name: 'Try again' })).toHaveCount(0)
})

test('a photo that is gone has nothing like it, and search goes on', async ({ page }) => {
  const { ml } = await start(page)
  ml.failSearch = 'gone'
  await page.goto(`/?like=${idOf(7)}`)
  await expect(page.getByRole('heading', { name: 'No other photos look like this one' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Try again' })).toHaveCount(0)
  await page.goto('/')
  await describable(page)
  await box(page).fill('beach')
  await box(page).press('Enter')
  await expect.poll(() => loaded(page)).toBe(4)
  expect(ml.searches).toHaveLength(2)
})

test('a photo moved to the trash leaves the results, and Undo brings it back', async ({ page }) => {
  await start(page)
  await page.goto('/?q=snow')
  await expect.poll(() => loaded(page)).toBe(2)
  const before = await names(page)
  await tiles(page).first().focus()
  await page.keyboard.press('x')
  await page.getByRole('button', { name: /trash/i }).first().click()
  await page.getByRole('dialog').getByRole('button', { name: /trash/i }).click()
  await expect.poll(() => loaded(page)).toBe(1)
  await page.getByRole('button', { name: 'Undo' }).click()
  await expect.poll(() => names(page)).toEqual(before)
})

test('"More like this" shows photos like the one in the viewer, and Back returns to it', async ({ page }) => {
  const { ml } = await start(page)
  await page.goto('/')
  await describable(page)
  await page.goto(`/?open=${idOf(7)}`)
  const viewer = page.getByRole('dialog').first()
  await viewer.getByRole('button', { name: 'More like this' }).click()
  await expect(page.getByRole('heading', { level: 1, name: 'More like this' })).toBeVisible()
  await expect(page).toHaveURL(new RegExp(`/\\?like=${idOf(7)}$`))
  await expect.poll(() => loaded(page)).toBe(2)
  expect(ml.searches.at(-1)).toEqual({ similarTo: idOf(7), filter: {}, limit: 100 })
  await expect(page.getByText('Photos that look like IMG_0007')).toBeVisible()
  await expectNoSeriousViolations(page)
  await page.goBack()
  await expect(viewer).toBeVisible()
})

test.describe('the notice', () => {
  test('is shown once, and moves nothing', async ({ page }) => {
    const { ml } = await start(page, { answered: false, people: { available: true } })
    await page.goto('/')
    await expect.poll(() => loaded(page)).toBe(12)
    const top = (await tiles(page).first().boundingBox())!.y
    await expect(notice(page)).toContainText('no photo is sent to anybody')
    await expect(notice(page)).toContainText('biometric data')
    await expect(notice(page)).toContainText('You can do the same with search, for the whole server.')
    expect((await tiles(page).first().boundingBox())!.y).toBe(top)
    await expectNoSeriousViolations(page)
    await notice(page).getByRole('button', { name: 'OK, keep both' }).click()
    await expect(notice(page)).toHaveCount(0)
    expect(await page.evaluate(() => document.activeElement !== document.body)).toBe(true)
    await expect.poll(() => ml.sent).toEqual([{ what: 'POST /api/ml/notice', body: { version: 1 } }])
    await page.reload()
    await describable(page)
    await expect(notice(page)).toHaveCount(0)
  })

  test('turns people off with everything stored, for the own library of a member', async ({ page }) => {
    const { ml } = await start(page, { owner: false, answered: false, people: { available: true } })
    ml.deleted = { faces: 31, people: 4, pictures: 31, vectors: 31 }
    await page.goto('/')
    await expect(notice(page)).toContainText('The owner of this server can do the same with search.')
    await notice(page).getByRole('button', { name: 'Turn people off' }).click()
    const dialog = page.getByRole('dialog', { name: 'Turn off people in your photos?' })
    await expect(dialog).toContainText('daily and weekly backups keep names')
    await expect(dialog).toContainText('unused and shown nowhere')
    await expectNoSeriousViolations(page)
    await dialog.getByRole('button', { name: 'Turn off and delete' }).click()
    const done = page.getByRole('dialog', { name: 'Turned off and deleted' })
    await expect(done).toContainText('4 people')
    await expect(done).toContainText('31 faces')
    await done.getByRole('button', { name: 'Done' }).click()
    await expect(notice(page)).toHaveCount(0)
    await expect.poll(() => ml.sent.map((s) => s.what)).toEqual(['POST /api/ml/people/delete', 'POST /api/ml/notice'])
    expect(ml.sent[0]!.body).toEqual({ scope: 'me' })
  })
})

test.describe('the Account section', () => {
  const section = (page: Page) => page.getByRole('region', { name: 'Smart search and people' })

  test('shows the owner the progress and the cost, and waits for the OK to spend', async ({ page }) => {
    const { ml } = await start(page, {
      search: { state: 'needs_ok', done: 20, total: 26000, costSoFarUsd: 0.004, costEstimateUsd: 2.4 },
      people: { available: true, state: 'indexing', done: 180, total: 262, failed: 2, costSoFarUsd: 0.01, costEstimateUsd: 0.02, secondsLeft: 240 },
    })
    await page.goto('/account')
    await expect(section(page)).toContainText('would cost about $2.40')
    await expect(section(page)).toContainText('180 of 262 photos')
    await expect(section(page)).toContainText('About 4 minutes left.')
    await expect(section(page)).toContainText('2 photos could not be looked at.')
    await expectNoSeriousViolations(page)
    await section(page).getByRole('button', { name: 'Continue' }).click()
    await expect(section(page).getByText('would cost about')).toHaveCount(0)
    await section(page).getByRole('button', { name: 'Pause' }).click()
    await expect(section(page).getByRole('button', { name: 'Resume' })).toBeVisible()
    expect(ml.sent.map((s) => s.body)).toEqual([{ continue: 'search' }, { paused: true }])
  })

  test('begins to move by itself when the uploads are through', async ({ page }) => {
    const { ml } = await start(page)
    let through = () => {}
    const held = new Promise<void>((resolve) => (through = resolve))
    await page.route('**/api/uploads', async (route) => {
      if (route.request().method() === 'POST') await held
      return route.fallback()
    })
    await page.goto('/')
    await describable(page)
    await page.locator('input[type=file]').first().setInputFiles({ name: 'new.jpg', mimeType: 'image/jpeg', buffer: Buffer.alloc(1000, 7) })
    await page.getByRole('link', { name: 'Account' }).first().click()
    await expect(section(page)).toContainText('12 of 12 photos')
    Object.assign(ml.search, { state: 'indexing', total: 13 })
    through()
    // Well before the 25 s after which the page asks without a reason.
    await expect(section(page)).toContainText('12 of 13 photos', { timeout: 12_000 })
    Object.assign(ml.search, { state: 'idle', done: 13 })
    await expect(section(page)).toContainText('13 of 13 photos')
  })

  test('turns search off and on, and says what was deleted', async ({ page }) => {
    const { ml } = await start(page, { people: { available: true } })
    ml.deleted = { faces: 0, people: 0, pictures: 0, vectors: 12 }
    await page.goto('/account')
    const toggle = section(page).getByRole('switch', { name: 'Search by description' })
    await expect(toggle).toBeChecked()
    // With the keyboard: Safari gives a clicked button no focus to return to.
    await toggle.press('Enter')
    const dialog = page.getByRole('dialog', { name: 'Turn off search by description?' })
    await dialog.getByRole('button', { name: 'Turn off, keep the data' }).click()
    await expect(toggle).not.toBeChecked()
    await expect(toggle).toBeFocused()
    expect(ml.sent.at(-1)).toEqual({ what: 'PUT /api/ml/server', body: { search: false } })
    await toggle.click()
    await expect(toggle).toBeChecked()
    await section(page).getByRole('button', { name: 'Delete search data' }).click()
    await page.getByRole('dialog', { name: 'Delete search data?' }).getByRole('button', { name: 'Delete' }).click()
    const done = page.getByRole('dialog', { name: 'Turned off and deleted' })
    await expect(done).toContainText('the numeric descriptions of 12 photos')
    await done.getByRole('button', { name: 'Done' }).click()
    await expect(toggle).not.toBeChecked()
  })

  test('puts a switch back when the server refuses', async ({ page }) => {
    await start(page, { owner: false, people: { available: true, onForMe: false, state: 'off' } })
    await page.route('**/api/ml/me', (route) => json(route, 503, { detail: { code: 'busy', message: 'Busy.' } }))
    await page.goto('/account')
    const toggle = section(page).getByRole('switch', { name: 'People in my photos' })
    await toggle.click()
    await expect(section(page).getByRole('alert')).toBeVisible()
    await expect(toggle).not.toBeChecked()
    // What is the owner's to decide or to pay is not shown.
    await expect(section(page).getByRole('switch')).toHaveCount(1)
    await expect(section(page)).not.toContainText('Cost')
  })
})

test('a server without the routes shows none of it and is asked once', async ({ page }) => {
  await mockLibrary(page, rows(), { role: 'owner' })
  let asked = 0
  await page.route('**/api/ml', (route) => {
    asked++
    return json(route, 404, { detail: { code: 'not_found', message: 'Not found.' } })
  })
  await page.goto('/')
  await expect.poll(() => asked).toBe(1)
  await expect(box(page)).toHaveAttribute('placeholder', 'Search by name or album')
  await box(page).fill('beach')
  await box(page).press('Enter')
  await expect.poll(() => loaded(page)).toBe(1)
  await expect(page.locator('.search-note')).toHaveCount(0)
  await page.getByRole('link', { name: 'Account' }).first().click()
  await expect(page.getByRole('heading', { level: 1, name: 'Account' })).toBeVisible()
  await expect(page.getByRole('region', { name: 'Smart search and people' })).toHaveCount(0)
  expect(asked).toBe(1)
})

test('the server is asked only after the first pictures', async ({ page }) => {
  const { library, ml } = await start(page)
  let thumbsBefore = -1
  await page.route('**/api/ml', (route) => {
    thumbsBefore = library.thumbs.length
    return route.fallback()
  })
  await page.goto('/')
  await describable(page)
  expect(thumbsBefore).toBeGreaterThan(0)
  expect(ml.asked).toBe(1)
})

test.describe('on a phone, in the dark', () => {
  test.use({ viewport: { width: 375, height: 740 }, colorScheme: 'dark' })

  test('the search, the viewer and the notice fit', async ({ page }) => {
    const { ml } = await start(page, { answered: false, people: { available: true } })
    await page.goto('/?q=beach')
    await expect(group(page, 'Weaker matches')).toBeAttached()
    const panel = (await notice(page).boundingBox())!
    const bar = (await page.getByRole('navigation', { name: 'Library tabs' }).boundingBox())!
    expect(panel.y + panel.height).toBeLessThanOrEqual(bar.y + 1)
    await expectNoSeriousViolations(page)
    await notice(page).getByRole('button', { name: 'OK, keep both' }).click()
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
    await tiles(page).nth(1).click()
    const viewer = page.getByRole('dialog').first()
    await viewer.getByRole('button', { name: /info/i }).first().click()
    await viewer.getByRole('button', { name: 'More like this' }).click()
    await expect(page.getByRole('heading', { level: 1, name: 'More like this' })).toBeVisible()
    await expect.poll(() => ml.searches.some((s) => s.similarTo)).toBe(true)
    await expectNoSeriousViolations(page)
  })
})
