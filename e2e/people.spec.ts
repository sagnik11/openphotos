import { expect as baseExpect, test, type Page } from '@playwright/test'
import { expectNoSeriousViolations } from './a11y'
import { idOf, loaded, makeRow, mockLibrary, tiles } from './libraryMock'
import { json, mockMl, type MlOptions } from './mlMock'
import { faceId, mockPeople, personId } from './peopleMock'

// People: the pages, the filter and the viewer, against a mocked server (docs/design/search-and-people.md, 7.3). The
// people are made up.

const expect = baseExpect.configure({ timeout: 15_000 })

const rows = () => Array.from({ length: 12 }, (_, i) => makeRow(i + 1, { sortKey: `2024-03-${String(i + 1).padStart(2, '0')}T10:00:00.000000`, width: 1600, height: 1200 }))

/** 1 Mina (1-8), 2 Otto (2, 3, 9), 3 and 4 without a name (4, 5, 6 and 10, 11, 12), 5 in two photos only. */
const WHO = [[1, 2, 3, 4, 5, 6, 7, 8], [2, 3, 9], [4, 5, 6], [10, 11, 12], [1, 2]]
const NAMES = ['Mina', 'Otto', null, null, null]

async function start(page: Page, options: MlOptions['people'] = {}, who = WHO) {
  const library = await mockLibrary(page, rows(), { role: 'owner' })
  const ml = await mockMl(page, library, { search: { available: false }, people: { available: true, ...options } })
  const people = await mockPeople(page, library, who, NAMES)
  return { library, ml, people }
}

const cards = (page: Page) => page.locator('.person-card')
const card = (page: Page, name: string | RegExp) => page.getByRole('link', { name })
const toast = (page: Page, text: string | RegExp) => page.getByText(text)
const undo = (page: Page) => page.getByRole('button', { name: 'Undo' })

test('lists people, named first, and leads from the navigation to a person and their photos', async ({ page, isMobile }) => {
  test.skip(isMobile, 'The side navigation is for wide screens.')
  await start(page)
  await page.goto('/')
  await page.getByRole('navigation', { name: 'Library', exact: true }).getByRole('link', { name: 'People' }).click()
  await expect(page.getByRole('heading', { level: 1, name: /People/ })).toBeVisible()
  await expect(page.getByText('Experimental')).toBeVisible()
  // Mina, Otto, then the groups without a name; not the one in two photos.
  await expect(cards(page)).toHaveCount(4)
  await expect(cards(page).nth(0)).toHaveAccessibleName(/^Mina\s*8 photos$/)
  await expect(cards(page).nth(1)).toHaveAccessibleName(/^Otto\s*3 photos$/)
  await expect(cards(page).nth(2)).toHaveAccessibleName(/^Unnamed person\s*3 photos$/)
  await expectNoSeriousViolations(page)

  await card(page, /^Mina/).click()
  await expect(page).toHaveURL(`/people/${personId(1)}`)
  await expect(page.getByRole('heading', { level: 1, name: /Mina/ })).toBeVisible()
  await expect.poll(() => loaded(page)).toBe(8)
  await expect(page.locator('.person-header__facts')).toContainText(/8 photos.*Mar 1/)
  await expectNoSeriousViolations(page)

  // The other filters work on a person, and the filter for people is not offered there.
  await expect(page.getByRole('button', { name: /^People/ })).toHaveCount(0)
  await tiles(page).first().click()
  await expect(page.getByRole('dialog')).toBeVisible()
  await page.keyboard.press('Escape')
  await page.goBack()
  await expect(cards(page)).toHaveCount(4)

  // The next time it is there from the start, before the server has said so: nothing moves.
  await page.route('**/api/ml', () => {})
  await page.goto('/')
  await expect(page.getByRole('navigation', { name: 'Library', exact: true }).getByRole('link', { name: 'People' })).toBeVisible()
  await expect(page.getByRole('button', { name: /^People/ })).toBeVisible()
})

test('names a person, and offers to merge when the name is taken', async ({ page }) => {
  const { people } = await start(page)
  await page.goto(`/people/${personId(3)}`)
  await page.getByRole('button', { name: 'Add name' }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByRole('button', { name: 'Save' }).click()
  await expect(dialog.getByText('Enter a name.')).toBeVisible()
  await dialog.getByLabel('Name').fill('Ada')
  await dialog.getByRole('button', { name: 'Save' }).click()
  await expect(page.getByRole('heading', { level: 1, name: /Ada/ })).toBeVisible()
  expect(people.sent).toEqual([{ what: `PATCH /api/people/${personId(3)}`, body: { name: 'Ada' } }])

  // F2 opens it again. Somebody has the new name already.
  await page.keyboard.press('F2')
  await dialog.getByLabel('Name').fill('mina')
  await expect(dialog.getByRole('button', { name: /^Mina/ })).toBeVisible()
  await dialog.getByRole('button', { name: 'Save' }).click()
  await expect(dialog.getByRole('heading', { name: 'Is this Mina, too?' })).toBeVisible()
  await expectNoSeriousViolations(page)
  await dialog.getByRole('button', { name: 'Yes, merge them' }).click()
  // On the page of the one that stays.
  await expect(page).toHaveURL(`/people/${personId(1)}`)
  await expect(toast(page, 'Merged into Mina.')).toBeVisible()
  expect(people.sent.at(-1)).toEqual({ what: 'POST /api/people/merge', body: { targetId: personId(1), sourceIds: [personId(3)] } })
  await undo(page).click()
  await expect(toast(page, 'They are apart again.')).toBeVisible()
  expect(people.people).toHaveLength(5)
})

test('merges chosen people and undoes it', async ({ page }) => {
  const { people } = await start(page)
  await page.goto('/people')
  await page.getByRole('button', { name: 'Select' }).click()
  await page.getByRole('checkbox', { name: /^Mina/ }).check()
  await page.getByRole('checkbox', { name: /^Unnamed person/ }).first().check()
  await expect(page.getByText('2 selected')).toBeVisible()
  await expectNoSeriousViolations(page)
  await page.keyboard.press('m')
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByRole('heading', { name: 'Merge 2 people into one?' })).toBeVisible()
  await expect(dialog.getByRole('radio', { name: /^Mina/ })).toBeChecked()
  await dialog.getByRole('button', { name: 'Merge' }).click()
  await expect(cards(page)).toHaveCount(3)
  await expect(toast(page, 'Merged into Mina.')).toBeVisible()
  await undo(page).click()
  await expect(cards(page)).toHaveCount(4)
  expect(people.sent.map((s) => s.what)).toEqual(['POST /api/people/merge', 'POST /api/people/merge/undo'])
})

test('hides a person and shows them again', async ({ page }) => {
  const { people } = await start(page)
  await page.goto(`/people/${personId(2)}`)
  await page.getByRole('button', { name: 'Hide' }).click()
  await expect(toast(page, 'Otto is hidden.')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Show again' })).toBeVisible()
  await page.getByRole('link', { name: '← All people' }).click()
  await expect(cards(page)).toHaveCount(3)
  await page.getByRole('link', { name: 'Hidden' }).click()
  await expect(page).toHaveURL('/people?tab=hidden')
  await expect(cards(page)).toHaveCount(1)
  await page.getByRole('button', { name: 'Show again' }).click()
  await expect(page.getByRole('heading', { name: 'Nobody is hidden' })).toBeVisible()
  await expect.poll(() => people.person(2).hidden).toBe(false)

  // A change that does not go through is taken back, and said.
  await page.getByRole('link', { name: 'People', exact: true }).last().click()
  await card(page, /^Otto/).click()
  people.failNext = true
  await page.getByRole('button', { name: 'Hide' }).click()
  await expect(toast(page, 'That could not be saved. Try again.')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Hide' })).toBeVisible()
})

test('removes a person and keeps the photos', async ({ page }) => {
  const { people, library } = await start(page)
  await page.goto(`/people/${personId(2)}`)
  await page.getByRole('button', { name: 'Remove' }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByText(/The photos stay/)).toBeVisible()
  await dialog.getByRole('button', { name: 'Remove' }).click()
  await expect(page).toHaveURL('/people')
  await expect(cards(page)).toHaveCount(3)
  expect(people.sent).toEqual([{ what: `DELETE /api/people/${personId(2)}`, body: null }])
  expect(library.rows).toHaveLength(12)
})

test('reviews faces: takes some out, moves some, deletes what is no face, and chooses the picture', async ({ page }) => {
  const { people } = await start(page)
  await page.goto(`/people/${personId(1)}`)
  await page.getByRole('link', { name: 'Review faces' }).click()
  await expect(page.getByRole('heading', { name: 'Faces of Mina' })).toBeVisible()
  const faces = page.getByRole('checkbox', { name: /^Face / })
  await expect(faces).toHaveCount(6)
  await page.getByRole('button', { name: 'Show more' }).click()
  await expect(faces).toHaveCount(8)
  await expectNoSeriousViolations(page)

  await faces.nth(0).check()
  await page.getByRole('button', { name: 'Not this person' }).click()
  await expect(faces).toHaveCount(7)
  await expect(toast(page, '1 face taken out.')).toBeVisible()
  await undo(page).click()
  await expect.poll(() => people.person(1).count).toBe(8)
  expect(people.sent.map((s) => s.body)).toEqual([
    { faceIds: [faceId(1, 1)], personId: null },
    { faceIds: [faceId(1, 1)], personId: personId(1) },
  ])

  // To a new person.
  await expect(faces).toHaveCount(6)
  await faces.nth(1).check()
  await faces.nth(2).check()
  await page.getByRole('button', { name: 'Move to…' }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByRole('button', { name: /^Otto/ })).toBeVisible()
  await expectNoSeriousViolations(page)
  await dialog.getByLabel('Find a person').fill('Lena')
  await dialog.getByRole('button', { name: 'New person “Lena”' }).click()
  await expect(toast(page, '2 faces moved to Lena.')).toBeVisible()
  await expect(faces).toHaveCount(4)
  expect(people.sent.at(-1)!.body).toEqual({ faceIds: [faceId(1, 2), faceId(1, 3)], newPerson: 'Lena' })

  // Not a face, asked first.
  await faces.nth(0).check()
  await page.getByRole('button', { name: 'Not a face' }).click()
  await dialog.getByRole('button', { name: 'Not a face' }).click()
  await expect(faces).toHaveCount(3)
  await expect.poll(() => people.sent.at(-1)!.what).toBe(`DELETE /api/faces/${faceId(1, 1)}`)

  await faces.nth(1).check()
  await page.getByRole('button', { name: 'Use as picture' }).click()
  await expect(toast(page, 'The picture is changed.')).toBeVisible()
  expect(people.person(1).coverFaceId).toBe(faceId(1, 5))

  // What did not go through is back in its place.
  people.failNext = true
  await faces.nth(0).check()
  await page.getByRole('button', { name: 'Not this person' }).click()
  await expect(toast(page, 'That could not be saved. Try again.')).toBeVisible()
  await expect(faces).toHaveCount(3)
})

test('answers suggestions one at a time, also with the keys', async ({ page }) => {
  const { people } = await start(page)
  people.suggestions = [
    { kind: 'face', face: { id: faceId(5, 1) }, person: people.person(1) },
    { kind: 'same', a: people.person(3), b: people.person(4) },
    { kind: 'same', a: people.person(2), b: people.person(4) },
  ]
  await page.goto('/people?tab=suggestions')
  const question = page.locator('.suggestion__question')
  await expect(question).toHaveText('Is this Mina?')
  await expectNoSeriousViolations(page)
  // Tapped twice in a hurry: one answer.
  await page.getByRole('button', { name: 'Yes' }).dblclick()
  await expect(question).toHaveText('Are these the same person?')
  await expect.poll(() => people.sent.length).toBe(1)
  expect(people.sent[0]!.body).toEqual({ kind: 'face', faceId: faceId(5, 1), personId: personId(1), answer: 'yes' })
  await page.waitForTimeout(450)
  await page.keyboard.press('ArrowRight')
  await expect(question).toHaveText('Is this Otto, too?')
  await page.waitForTimeout(450)
  await page.keyboard.press('n')
  await expect(page.getByRole('heading', { name: 'No questions left' })).toBeVisible()
  expect(people.sent[1]!.body).toEqual({ kind: 'same', a: personId(2), b: personId(4), answer: 'no' })

  // An answer that is lost brings the question back.
  await page.reload()
  await expect(question).toHaveText('Are these the same person?')
  people.failNext = true
  await page.keyboard.press('y')
  await expect(toast(page, 'An answer could not be saved, so the question is back.')).toBeVisible()
  await expect(question).toHaveText('Are these the same person?')
})

test('filters by people: any of them, or all together', async ({ page, isMobile }) => {
  test.skip(isMobile, 'The filter sheet has the same content.')
  const { library } = await start(page)
  await page.goto('/')
  await expect.poll(() => loaded(page)).toBe(12)
  const facet = page.getByRole('button', { name: /^People/ })
  await facet.click()
  await page.getByRole('checkbox', { name: /^Mina/ }).check()
  await expect.poll(() => loaded(page)).toBe(8)
  await page.getByRole('checkbox', { name: /^Otto/ }).check()
  await expect.poll(() => loaded(page)).toBe(9)
  const panel = (await page.getByRole('dialog', { name: /^People/ }).boundingBox())!
  expect(panel.x + panel.width).toBeLessThanOrEqual(page.viewportSize()!.width)
  await expectNoSeriousViolations(page)
  await page.getByRole('radio', { name: 'All together' }).click()
  await expect.poll(() => loaded(page)).toBe(2)
  await expect.poll(() => library.facetRequests.at(-1)).toEqual({ personIds: [personId(1), personId(2)], peopleMatch: 'all' })
  await expect(page).toHaveURL(`/?person=${personId(1)}%2C${personId(2)}&pm=all`)
  await page.keyboard.press('Escape')
  await expect(page.getByRole('button', { name: 'Remove People: Mina' })).toBeVisible()
  await page.reload()
  await expect.poll(() => loaded(page)).toBe(2)
  await page.getByRole('button', { name: 'Remove People: Otto' }).click()
  await expect.poll(() => loaded(page)).toBe(8)
})

test('the viewer says who is in the photo and draws boxes that stay on the faces', async ({ page }) => {
  const { people } = await start(page, {}, [[12, 11, 10], [12, 1, 2], [12, 9]])
  await page.goto('/')
  await expect.poll(() => loaded(page)).toBe(12)
  await tiles(page).first().click()
  await expect(page.getByRole('dialog')).toBeVisible()
  const info = page.getByRole('button', { name: /info/i }).first()
  if ((await info.getAttribute('aria-pressed')) !== 'true') await info.click()
  const row = page.getByRole('region', { name: 'People' })
  await expect(row.getByRole('link', { name: 'Mina' })).toBeVisible()
  await expect(row.getByRole('link', { name: 'Unnamed' })).toBeVisible()
  await row.getByRole('button', { name: 'Show faces' }).click()
  const boxes = page.locator('.face-box')
  await expect(boxes).toHaveCount(3)
  await expectNoSeriousViolations(page)

  /** Where the first box is, in parts of the picture. */
  const place = () =>
    page.evaluate(() => {
      const picture = document.querySelector('.zoom-stage img, .lightbox-stage img')!.getBoundingClientRect()
      const box = document.querySelector('.face-box')!.getBoundingClientRect()
      return [(box.x - picture.x) / picture.width, (box.y - picture.y) / picture.height, box.width / picture.width, box.height / picture.height].map((v) => Math.round(v * 100) / 100)
    })
  await expect.poll(place).toEqual([0.1, 0.2, 0.2, 0.3])
  await page.keyboard.press('+')
  await page.keyboard.press('+')
  await page.waitForTimeout(500)
  await expect.poll(place).toEqual([0.1, 0.2, 0.2, 0.3])
  await page.keyboard.press('0')

  // A box leads to the person, and Back to the photo.
  await boxes.first().focus()
  await page.keyboard.press('Enter')
  await expect(page).toHaveURL(`/people/${personId(1)}`)
  await expect(page.getByRole('heading', { level: 1, name: /Mina/ })).toBeVisible()
  await page.goBack()
  await expect(page.getByRole('dialog')).toBeVisible()
  await expect(row.getByRole('link', { name: 'Mina' })).toBeVisible()
  expect(people.photosAsked).toEqual([idOf(12)]) // once
  // Without the panel nobody asked who is in the next one.
  await page.keyboard.press('i')
  await expect(row).toHaveCount(0)
  // There is a next one once the timeline behind it is back.
  await expect(page.locator('.lightbox-nav--next')).toHaveAttribute('aria-disabled', 'false')
  await page.keyboard.press('ArrowRight')
  await expect(page.getByRole('dialog', { name: /IMG_0011/ })).toBeVisible()
  await page.waitForTimeout(300)
  expect(people.photosAsked).toEqual([idOf(12)])
})

test('says when people is off, still working, or has found nobody', async ({ page }) => {
  const { ml, people } = await start(page, { on: false, state: 'off' })
  await page.goto('/people')
  await expect(page.getByRole('heading', { name: 'People is turned off' })).toBeVisible()
  await expect(page.getByText('You can turn it on in Account.')).toBeVisible()
  await expect(page.getByRole('link', { name: 'Go to Account' })).toBeVisible()
  // Somebody who is not the owner cannot.
  ml.people.on = null
  await page.reload()
  await expect(page.getByText('The owner of this server has turned it off.')).toBeVisible()
  expect(people.sent).toEqual([])

  people.people = []
  Object.assign(ml.people, { on: true, state: 'indexing', done: 40, total: 200 })
  await page.reload()
  await expect(page.getByRole('heading', { name: 'Still looking' })).toBeVisible()
  await expect(page.getByRole('progressbar')).toBeVisible()
  await expectNoSeriousViolations(page)

  Object.assign(ml.people, { state: 'idle', done: 200 })
  await page.reload()
  await expect(page.getByRole('heading', { name: 'Nobody found yet' })).toBeVisible()
  await page.goto(`/people/${personId(1)}`)
  await expect(page.getByRole('heading', { name: 'This person is not here' })).toBeVisible()
})

test('a server without the routes shows nothing of people', async ({ page }) => {
  await mockLibrary(page, rows(), { role: 'owner' })
  await page.route(/\/api\/(ml|people|faces|search)(\/|\?|$)/, (route) => json(route, 404, { detail: { code: 'not_found', message: 'Not found.' } }))
  const asked: string[] = []
  page.on('request', (r) => asked.push(new URL(r.url()).pathname))
  await page.goto('/')
  await expect.poll(() => asked.filter((path) => path === '/api/ml').length).toBe(1)
  await expect.poll(() => loaded(page)).toBe(12)
  await expect(page.getByRole('link', { name: 'People' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: /^People/ })).toHaveCount(0)
  await tiles(page).first().click()
  await expect(page.getByRole('dialog')).toBeVisible()
  await expect(page.getByRole('region', { name: 'People' })).toHaveCount(0)
  expect(asked.filter((path) => /people|faces/.test(path))).toEqual([])
  await page.goto('/people')
  await expect(page.getByRole('heading', { name: 'No people here' })).toBeVisible()
})

test.describe('on a phone', () => {
  test.use({ viewport: { width: 375, height: 740 }, colorScheme: 'dark' })

  test('People is on the Albums page, and everything fits', async ({ page }) => {
    const { people } = await start(page)
    people.suggestions = [{ kind: 'same', a: people.person(3), b: people.person(4) }]
    await page.goto('/albums')
    const link = page.getByRole('main').getByRole('link', { name: 'People' })
    await expect(link).toBeVisible()
    expect((await link.boundingBox())!.height).toBeGreaterThanOrEqual(44)
    await link.click()
    await expect(cards(page)).toHaveCount(4)
    const fits = async () => expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375)
    await fits()
    await expectNoSeriousViolations(page)
    await page.getByRole('link', { name: 'Suggestions' }).click()
    await expect(page.locator('.suggestion__question')).toBeVisible()
    await fits()
    await expectNoSeriousViolations(page)
    await page.goto(`/people/${personId(1)}/faces`)
    await expect(page.getByRole('checkbox', { name: /^Face / })).toHaveCount(6)
    await fits()
    await page.goto(`/people/${personId(1)}`)
    await expect.poll(() => loaded(page)).toBe(8)
    await fits()
    await expectNoSeriousViolations(page)
  })
})
