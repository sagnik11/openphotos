import { expect as baseExpect, test, type Page } from '@playwright/test'
import { expectNoSeriousViolations } from './a11y'
import { idOf, loaded, makeRow, mockLibrary, tiles } from './libraryMock'
import { mockTags, tagId } from './tagsMock'

// The user's own tags: in the viewer, on a selection, as a filter and on their page, against a mocked server
// (server/README.md, "Tags"). The tags are made up.

const expect = baseExpect.configure({ timeout: 15_000 })

/** 1 Beach (1, 2, 3), 2 Family (3, 4), 3 Unused. */
const TAGS = { Beach: [1, 2, 3], Family: [3, 4], Unused: [] }

async function start(page: Page, on: Record<string, number[]> = TAGS) {
  const library = await mockLibrary(page, Array.from({ length: 6 }, (_, i) => makeRow(i + 1)), { role: 'owner' })
  return { library, tags: await mockTags(page, library, on) }
}

const field = (page: Page) => page.getByRole('combobox', { name: 'Add a tag' })
const select = (page: Page, n: number) => page.getByRole('gridcell', { name: new RegExp(`IMG_000${n}`) }).getByRole('checkbox').click()
const bar = (page: Page) => page.getByRole('toolbar', { name: 'Selection actions' })

test('adds a tag to a photo with completion, and takes one off', async ({ page }) => {
  const { tags } = await start(page)
  // On a wide screen the info panel is open.
  await page.goto(`/?open=${idOf(1)}`)
  const section = page.getByRole('region', { name: 'Tags' })
  await expect(section.getByRole('link', { name: 'Beach' })).toBeVisible()

  // Typing completes, without what the photo has; the arrow and Enter take it. The viewer's keys stay out of it.
  await field(page).pressSequentially('fa')
  await expect(page.getByRole('option')).toHaveText(['Family', 'New tag “fa”'])
  await expectNoSeriousViolations(page)
  await field(page).press('ArrowDown')
  await field(page).press('Enter')
  await expect(section.getByRole('link', { name: 'Family' })).toBeVisible()
  await expect(section.getByText('Added Family.')).toBeAttached()

  // Enter takes a new one as it was typed. Esc closes the list and not the viewer.
  await field(page).fill('  Goa  2024 ')
  await field(page).press('Escape')
  await expect(page.getByRole('option')).toHaveCount(0)
  await field(page).press('Enter')
  await expect(section.getByRole('link', { name: 'Goa 2024' })).toBeVisible()

  await section.getByRole('button', { name: 'Remove Beach' }).click()
  await expect(section.getByRole('link')).toHaveText(['Family', 'Goa 2024'])
  await expect(field(page)).toBeFocused()
  expect(tags.sent).toEqual([
    { what: 'POST /api/tags/apply', body: { assetIds: [idOf(1)], add: ['Family'], remove: [] } },
    { what: 'POST /api/tags/apply', body: { assetIds: [idOf(1)], add: ['Goa 2024'], remove: [] } },
    { what: 'POST /api/tags/apply', body: { assetIds: [idOf(1)], add: [], remove: [tagId(1)] } },
  ])

  // What did not work is said, and what was there stays.
  tags.failNext = true
  await section.getByRole('button', { name: 'Remove Family' }).click()
  await expect(section.getByRole('alert')).toBeVisible()
  await expect(section.getByRole('link')).toHaveText(['Family', 'Goa 2024'])

  // A tag leads to its photos.
  await section.getByRole('link', { name: 'Family' }).click()
  await expect(page).toHaveURL(`/?tag=${tagId(2)}`)
  await expect.poll(() => loaded(page)).toBe(3)
})

test('changes the tags of a selection: on all of them, on some, new ones', async ({ page }) => {
  const { tags } = await start(page)
  await page.goto('/')
  for (const n of [1, 3]) await select(page, n)
  await bar(page).getByRole('button', { name: 'Tags' }).click()
  const dialog = page.getByRole('dialog', { name: 'Tags of 2 photos' })
  const beach = dialog.getByRole('checkbox', { name: 'Beach' })
  const family = dialog.getByRole('checkbox', { name: /^Family/ })
  await expect(beach).toBeChecked()
  await expect(family).toBeChecked({ indeterminate: true })
  await expect(family).toHaveAccessibleName('Family on 1 of 2')
  await expectNoSeriousViolations(page)

  // Off all, on all, and two new ones: the second is only typed, and Save takes it too.
  await beach.uncheck()
  await family.click()
  await expect(family).toBeChecked()
  await field(page).fill('Trip')
  await field(page).press('Enter')
  await expect(dialog.getByRole('checkbox', { name: 'Trip' })).toBeChecked()
  await field(page).fill('Sunset')
  await dialog.getByRole('button', { name: 'Save' }).click()
  await expect(page.getByText('Tags of 2 photos saved.')).toBeVisible()
  await expect(dialog).toHaveCount(0)
  await expect(bar(page)).toHaveCount(0)
  expect(tags.sent).toHaveLength(1)
  const { body } = tags.sent[0] as { body: { assetIds: string[]; add: string[]; remove: string[] } }
  expect([...body.assetIds].sort()).toEqual([idOf(1), idOf(3)])
  expect(body).toMatchObject({ add: ['Trip', 'Family', 'Sunset'], remove: [tagId(1)] })
})

test('filters by tags, any of them or all, and finds a tag by its name', async ({ page }) => {
  const { library } = await start(page)
  await page.goto('/')
  await expect.poll(() => loaded(page)).toBe(6)
  await page.getByRole('button', { name: /^Tags/ }).click()
  const panel = page.getByRole('dialog', { name: 'Tags' })
  await expect(panel.getByRole('checkbox')).toHaveCount(2)
  await panel.getByRole('checkbox', { name: 'Beach 3' }).check()
  await expect.poll(() => loaded(page)).toBe(3)
  await panel.getByRole('checkbox', { name: /^Family/ }).check()
  await expect.poll(() => loaded(page)).toBe(4)
  await panel.getByText('All of them').click()
  await expect.poll(() => loaded(page)).toBe(1)
  await expect.poll(() => library.facetRequests.at(-1)).toMatchObject({ tagIds: [tagId(1), tagId(2)], tagsMatch: 'all' })
  await expectNoSeriousViolations(page)
  await page.keyboard.press('Escape')

  // The same from the address, with names on the chips. One that is gone can be taken out.
  await page.goto(`/?tag=${tagId(1)},${tagId(77)}`)
  await expect(page.getByRole('button', { name: 'Remove Tag: Beach' })).toBeVisible()
  await page.getByRole('button', { name: 'Remove Tag: Deleted tag' }).click()
  await expect(page).toHaveURL(`/?tag=${tagId(1)}`)

  await page.goto('/')
  await page.getByRole('textbox', { name: 'Search photos' }).fill('famil')
  await expect.poll(() => loaded(page)).toBe(2)
})

test('a tag in the search text: a question, or a filter after "tagged"', async ({ page }) => {
  await start(page)
  await page.goto('/')
  await expect.poll(() => loaded(page)).toBe(6)
  const box = page.getByRole('textbox', { name: 'Search photos' })
  await box.fill('beach')
  await page.getByRole('group', { name: '“beach”: did you mean' }).getByRole('button', { name: 'Tag: Beach' }).click()
  await expect(page).toHaveURL(`/?tag=${tagId(1)}`)
  await expect.poll(() => loaded(page)).toBe(3)

  // Together with the one that is chosen.
  await box.fill('tagged family')
  await expect(page.getByRole('group', { name: 'What your search means' })).toContainText('Tag: Family')
  await box.press('Enter')
  await expect.poll(() => new URL(page.url()).searchParams.get('tm')).toBe('all')
  await expect.poll(() => loaded(page)).toBe(1)
  await expect(box).toHaveValue('')
  await expectNoSeriousViolations(page)
})

test('a list filtered by a tag follows when the tag is taken off', async ({ page }) => {
  await start(page)
  await page.goto(`/?tag=${tagId(1)}`)
  await expect.poll(() => loaded(page)).toBe(3)
  await select(page, 2)
  await bar(page).getByRole('button', { name: 'Tags' }).click()
  const dialog = page.getByRole('dialog', { name: 'Tags of 1 photo' })
  await dialog.getByRole('checkbox', { name: 'Beach' }).uncheck()
  await dialog.getByRole('button', { name: 'Save' }).click()
  await expect(tiles(page)).toHaveCount(2)
})

test('the Tags page lists, renames, merges and deletes', async ({ page }) => {
  const { tags } = await start(page)
  await page.goto('/tags')
  const rows = page.locator('.tag-rows > li')
  await expect(rows).toHaveCount(3)
  await expect(page.getByRole('link', { name: 'Beach 3 photos' })).toHaveAttribute('href', `/?tag=${tagId(1)}`)
  await expectNoSeriousViolations(page)

  await page.getByRole('button', { name: 'Rename Unused' }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('Name').fill(' ')
  await dialog.getByRole('button', { name: 'Save' }).click()
  await expect(dialog.getByText('Enter a name.')).toBeVisible()
  await dialog.getByLabel('Name').fill('Used')
  await dialog.getByRole('button', { name: 'Save' }).click()
  await expect(page.getByText('Renamed to Used.')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Rename Used' })).toBeFocused()

  // A name that is there: it asks, and nothing has happened yet.
  await page.getByRole('button', { name: 'Rename Family' }).click()
  await dialog.getByLabel('Name').fill('beach')
  await dialog.getByRole('button', { name: 'Save' }).click()
  await expect(dialog.getByRole('heading', { name: 'There is already a tag “Beach”' })).toBeVisible()
  await expectNoSeriousViolations(page)
  expect(tags.tags).toHaveLength(3)
  await dialog.getByRole('button', { name: 'Merge' }).click()
  await expect(page.getByText('Merged into Beach.')).toBeVisible()
  await expect(page.getByRole('link', { name: 'Beach 4 photos' })).toBeVisible()
  await expect(rows).toHaveCount(2)

  await page.getByRole('button', { name: 'Delete Beach' }).click()
  await expect(dialog.getByText('It is taken off 4 photos. The photos themselves stay.')).toBeVisible()
  await dialog.getByRole('button', { name: 'Delete' }).click()
  await expect(page.getByText('Deleted the tag Beach.')).toBeVisible()
  await expect(rows).toHaveCount(1)
  // Focus is on the tag that took its place, not nowhere.
  await expect(page.getByRole('link', { name: 'Used 0 photos' })).toBeFocused()
  expect(tags.sent.map((r) => r.what)).toEqual([`PATCH /api/tags/${tagId(3)}`, `PATCH /api/tags/${tagId(2)}`, `PATCH /api/tags/${tagId(2)}`, `DELETE /api/tags/${tagId(1)}`])
})

test('says what to do while there are no tags', async ({ page }) => {
  await start(page, {})
  await page.goto('/tags')
  await expect(page.getByRole('heading', { name: 'No tags yet' })).toBeVisible()
})

test.describe('on a phone', () => {
  test.use({ viewport: { width: 375, height: 740 }, colorScheme: 'dark' })

  test('Tags is on the Albums page, and everything fits', async ({ page }) => {
    await start(page, { ...TAGS, ['A tag with a name that is much longer than a phone is wide, as they come from imports']: [1] })
    await page.goto('/albums')
    const link = page.getByRole('main').getByRole('link', { name: 'Tags' })
    await expect(link).toBeVisible()
    expect((await link.boundingBox())!.height).toBeGreaterThanOrEqual(44)
    await link.click()
    await expect(page.locator('.tag-rows > li')).toHaveCount(4)
    const fits = async () => expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375)
    await fits()
    await expectNoSeriousViolations(page)

    await page.goto(`/?open=${idOf(1)}`)
    await page.getByRole('button', { name: 'Info', exact: true }).click()
    await expect(page.getByRole('region', { name: 'Tags' }).getByRole('link')).toHaveCount(2)
    await fits()
    await expectNoSeriousViolations(page)

    await page.goto('/')
    await select(page, 1)
    await bar(page).getByRole('button', { name: 'Tags' }).click()
    await expect(page.getByRole('dialog').getByRole('checkbox')).toHaveCount(2)
    await fits()
    await expectNoSeriousViolations(page)
  })
})
