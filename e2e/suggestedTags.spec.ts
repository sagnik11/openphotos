import { expect as baseExpect, test, type Page } from '@playwright/test'
import { expectNoSeriousViolations } from './a11y'
import { idOf, makeRow, mockLibrary } from './libraryMock'
import { mockMl, type MlOptions } from './mlMock'
import { mockSuggested } from './suggestedTagsMock'
import { mockTags, tagId } from './tagsMock'

// Suggested tags in the viewer, on the Tags page and by word, against a mocked server (server/README.md, "Suggested
// tags"). What the photos show is made up.

const expect = baseExpect.configure({ timeout: 15_000 })

const ids = (...numbers: number[]) => numbers.map((n) => idOf(n))

/** The user has the tag "sea" on photo 1. Smart search sees the sea on 1 to 4, a dog on 2 and snow on 2 and 5. */
async function start(page: Page, ml: MlOptions = {}) {
  const library = await mockLibrary(page, Array.from({ length: 6 }, (_, i) => makeRow(i + 1)), { role: 'owner' })
  await mockMl(page, library, ml)
  const tags = await mockTags(page, library, { sea: [1] })
  return { tags, suggested: await mockSuggested(page, tags, { sea: ids(1, 2, 3, 4), dog: ids(2), snow: ids(2, 5) }) }
}

test('in the viewer: one click adds a tag, one says no', async ({ page }) => {
  const { suggested } = await start(page)
  await page.goto(`/?open=${idOf(2)}`)
  const section = page.getByRole('region', { name: 'Tags' })
  const group = section.getByRole('group', { name: 'Suggested' })
  // The user's own spelling of a tag that is there.
  await expect(group.getByRole('button')).toHaveText(['sea', '', 'Dog', '', 'Snow', ''])
  await expectNoSeriousViolations(page)

  await group.getByRole('button', { name: 'Add Dog' }).click()
  await expect(section.getByRole('link', { name: 'Dog' })).toBeVisible()
  await expect(group.getByRole('button', { name: 'Add Dog' })).toHaveCount(0)
  await expect(group.getByRole('button', { name: 'Add Snow' })).toBeFocused()

  await group.getByRole('button', { name: 'Not Snow' }).click()
  await expect(group.getByRole('button', { name: 'Add Snow' })).toHaveCount(0)
  await expect(section.getByText('Snow isn’t suggested for this photo again.')).toBeAttached()

  // What did not work is said, and the suggestion stays. After the last one the field for a tag has the focus.
  suggested.failNext = true
  await group.getByRole('button', { name: 'Not sea' }).click()
  await expect(section.getByRole('alert')).toBeVisible()
  await group.getByRole('button', { name: 'Not sea' }).click()
  await expect(group).toHaveCount(0)
  await expect(page.getByRole('combobox', { name: 'Add a tag' })).toBeFocused()
  expect(suggested.sent).toEqual([
    { what: 'POST /api/tags/suggested/dog', body: { yes: ids(2), no: [], name: 'Dog' } },
    { what: 'POST /api/tags/suggested/snow', body: { yes: [], no: ids(2), name: 'Snow' } },
    { what: 'POST /api/tags/suggested/sea', body: { yes: [], no: ids(2), name: 'sea' } },
    { what: 'POST /api/tags/suggested/sea', body: { yes: [], no: ids(2), name: 'sea' } },
  ])
})

test('by word: untick the wrong ones and add the tag to the others', async ({ page }) => {
  const { tags, suggested } = await start(page)
  await page.goto('/tags')
  const section = page.getByRole('region', { name: 'Suggested' })
  await expect(section.locator('.tag-rows a')).toHaveText(['sea 3 photos', 'Snow 2 photos', 'Dog 1 photo'])
  await expectNoSeriousViolations(page)
  await section.getByRole('link', { name: 'sea 3 photos' }).click()
  await expect(page).toHaveURL('/tags/suggested/sea')
  await expect(page.getByRole('heading', { name: 'Suggested: sea' })).toBeVisible()
  const boxes = page.getByRole('main').getByRole('checkbox')
  await expect(boxes).toHaveCount(3)
  await expect(page.getByText('3 of 3 ticked')).toBeVisible()
  await expectNoSeriousViolations(page)

  await page.getByRole('checkbox', { name: 'IMG_0003' }).uncheck()
  await expect(page.getByText('2 of 3 ticked')).toBeVisible()
  await expectNoSeriousViolations(page)
  await page.getByRole('button', { name: 'Add tag “sea”' }).click()
  await expect(page.getByText('Added sea to 2 photos.')).toBeVisible()
  await expect(page).toHaveURL('/tags')
  await expect(page.getByRole('link', { name: 'sea 3 photos' })).toHaveAttribute('href', `/?tag=${tagId(1)}`)
  await expect(section.locator('.tag-rows a')).toHaveText(['Snow 2 photos', 'Dog 1 photo'])
  expect(suggested.sent).toEqual([{ what: 'POST /api/tags/suggested/sea', body: { yes: ids(2, 4), no: ids(3), name: 'sea' } }])
  expect(tags.sent).toEqual([])

  // None of them: no tag is made.
  await section.getByRole('link', { name: /^Dog/ }).click()
  await page.getByRole('button', { name: 'Untick all' }).click()
  await page.getByRole('button', { name: 'None of these' }).click()
  await expect(page.getByText('Dog isn’t suggested for these photos again.')).toBeVisible()
  await expect(section.locator('.tag-rows a')).toHaveText(['Snow 2 photos'])
  expect(tags.tags.map((tag) => tag.name)).toEqual(['sea'])

  await page.goto('/tags/suggested/nothing')
  await expect(page.getByRole('heading', { name: 'There is no such suggestion' })).toBeVisible()
})

test('a word is switched off and on again', async ({ page }) => {
  await start(page)
  await page.goto('/tags')
  const section = page.getByRole('region', { name: 'Suggested' })
  await section.getByRole('button', { name: 'Don’t suggest Snow' }).click()
  await expect(section.getByText('1 word you switched off')).toBeVisible()
  await expect(section.getByRole('heading', { name: 'Suggested' })).toBeFocused()
  await expect(section.locator('.tag-rows a')).toHaveText(['sea 3 photos', 'Dog 1 photo'])
  await section.getByText('1 word you switched off').click()
  await expectNoSeriousViolations(page)
  await section.getByRole('button', { name: 'Suggest again: Snow' }).click()
  await expect(section.locator('.tag-rows a')).toHaveText(['sea 3 photos', 'Snow 2 photos', 'Dog 1 photo'])
  await expect(section.getByText('you switched off')).toHaveCount(0)
})

test('says that more may come while the server is still reading', async ({ page }) => {
  const { suggested } = await start(page)
  suggested.state = 'loading'
  await page.goto('/tags')
  const section = page.getByRole('region', { name: 'Suggested' })
  await expect(section.getByText('Still looking through your photos. More may come.')).toBeVisible()
  suggested.state = 'ready'
  await expect(section.getByText('Still looking through your photos. More may come.')).toHaveCount(0)
  await expect(section.locator('.tag-rows a')).toHaveCount(3)
})

test('nothing is asked or shown while smart search is off', async ({ page }) => {
  await start(page, { search: { on: false, state: 'off' } })
  const asked: string[] = []
  page.on('request', (request) => request.url().includes('/api/') && request.url().includes('suggested') && asked.push(request.url()))
  await page.goto('/tags')
  await expect(page.getByRole('link', { name: 'sea 1 photo' })).toBeVisible()
  await page.goto(`/?open=${idOf(2)}`)
  await expect(page.getByRole('region', { name: 'Tags' }).getByText('No tags yet.')).toBeVisible()
  await expect(page.getByRole('region', { name: 'Suggested' })).toHaveCount(0)
  await expect(page.getByRole('group', { name: 'Suggested' })).toHaveCount(0)
  expect(asked).toEqual([])
})

test.describe('on a phone', () => {
  test.use({ viewport: { width: 375, height: 740 }, colorScheme: 'dark' })

  test('everything fits', async ({ page }) => {
    await start(page)
    const fits = async () => expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375)
    await page.goto('/tags')
    await expect(page.getByRole('region', { name: 'Suggested' }).locator('.tag-rows a')).toHaveCount(3)
    await fits()
    await expectNoSeriousViolations(page)
    await page.goto('/tags/suggested/sea')
    await expect(page.getByRole('main').getByRole('checkbox')).toHaveCount(3)
    await fits()
    await expectNoSeriousViolations(page)
    await page.goto(`/?open=${idOf(2)}`)
    await page.getByRole('button', { name: 'Info', exact: true }).click()
    const add = page.getByRole('button', { name: 'Add Dog' })
    await expect(add).toBeVisible()
    expect((await add.boundingBox())!.height).toBeGreaterThanOrEqual(44)
    await fits()
    await expectNoSeriousViolations(page)
  })
})
