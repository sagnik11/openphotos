import { expect as baseExpect, test, type Page } from '@playwright/test'
import { expectNoSeriousViolations } from './a11y'
import { idOf, loaded, makeRow, mockLibrary } from './libraryMock'
import { mockMl, type MlOptions } from './mlMock'
import { mockPeople, personId } from './peopleMock'
import { GOA, located, PARIS } from './placesMock'

// People, places and dates in the text of the search box (src/search), against a mocked server. The people are made up.

const expect = baseExpect.configure({ timeout: 15_000 })

/** 1 to 6 in July 2025 (1 to 3 in Goa), 7 to 12 in March 2024 (7 and 8 in Paris); 3 and 9 are favorites. */
const rows = () =>
  Array.from({ length: 12 }, (_, i) =>
    makeRow(i + 1, {
      sortKey: `${i < 6 ? '2025-07' : '2024-03'}-${String(i + 1).padStart(2, '0')}T10:00:00.000000`,
      favorite: [3, 9].includes(i + 1),
      ...(i < 3 && located(GOA)),
      ...([6, 7].includes(i) && located(PARIS)),
    }),
  )

/** Anna in 1, 2, 3 and 7; Ben in 2 and 8; two of the name Clara. */
const WHO = [[1, 2, 3, 7], [2, 8], [4, 5, 6], [9, 10]]
const NAMES = ['Anna', 'Ben', 'Clara Berg', 'Clara Holm']

async function start(page: Page, options: MlOptions = {}) {
  await page.clock.setFixedTime(new Date('2026-05-10T12:00:00'))
  const library = await mockLibrary(page, rows(), { role: 'owner' })
  const ml = await mockMl(page, library, { people: { available: true }, ...options })
  if (options.people?.available !== false) await mockPeople(page, library, WHO, NAMES)
  for (const n of [1, 2, 7, 8]) ml.shows.set(idOf(n), ['beach'])
  return { library, ml }
}

const box = (page: Page) => page.getByRole('textbox', { name: 'Search photos' })
const help = (page: Page) => page.getByRole('group', { name: 'What your search means' })
const active = (page: Page) => page.getByRole('group', { name: 'Active filters' })
const param = (page: Page, name: string) => new URL(page.url()).searchParams.get(name)
const names = (library: { facetRequests: object[] }) => library.facetRequests.filter((body) => Object.keys(body).length === 0).length

test('people and dates in the text become filters, and the rest is looked for', async ({ page }) => {
  const { ml } = await start(page)
  await page.goto('/')
  await expect.poll(() => loaded(page)).toBe(12)
  await box(page).fill('Anna at the beach last summer')
  await expect(help(page)).toContainText('People: Anna')
  await expect(help(page)).toContainText('Jun 1, 2025 to Aug 31, 2025')
  // Only an offer until Enter.
  expect(param(page, 'person')).toBeNull()
  await expectNoSeriousViolations(page)

  await box(page).press('Enter')
  await expect(box(page)).toHaveValue('at the beach')
  await expect.poll(() => param(page, 'person')).toBe(personId(1))
  expect(param(page, 'from')).toBe('2025-06-01')
  await expect(active(page)).toContainText('People: Anna')
  await expect(active(page)).toContainText('Search: at the beach')
  await expect.poll(() => loaded(page)).toBe(2)
  expect(ml.searches.at(-1)).toEqual({ text: 'at the beach', filter: { personIds: [personId(1)], takenFrom: '2025-06-01', takenTo: '2025-09-01' }, limit: 200 })
  await expect(help(page)).toHaveCount(0)
  await expectNoSeriousViolations(page)

  // One filter is taken away, the other becomes words again, where it was, and stays that.
  await active(page).getByRole('button', { name: 'Remove Jun 1, 2025 to Aug 31, 2025' }).click()
  await expect.poll(() => loaded(page)).toBe(3)
  await active(page).getByRole('button', { name: 'Use “Anna” as text' }).click()
  await expect(box(page)).toHaveValue('Anna at the beach')
  await expect.poll(() => param(page, 'person')).toBeNull()
  await expect.poll(() => ml.searches.at(-1)).toMatchObject({ text: 'Anna at the beach', filter: {} })
  await box(page).press('Enter')
  await expect(box(page)).toHaveValue('Anna at the beach')
  expect(param(page, 'person')).toBeNull()

  // Back brings the filters again.
  await page.goBack()
  await expect.poll(() => param(page, 'person')).toBe(personId(1))
  await expect(box(page)).toHaveValue('at the beach')
})

test('only filters are left: no description is looked for', async ({ page }) => {
  const { ml } = await start(page)
  await page.goto('/')
  await expect.poll(() => loaded(page)).toBe(12)
  await box(page).fill('Anna 2024')
  await expect(help(page)).toContainText('Year: 2024')
  await box(page).press('Enter')
  await expect(box(page)).toHaveValue('')
  await expect.poll(() => loaded(page)).toBe(1)
  await page.waitForTimeout(1_200)
  expect(ml.searches).toHaveLength(0)
})

test('the names are asked for once, and only when the box is used', async ({ page }) => {
  const { library } = await start(page)
  await page.goto('/?type=photo')
  await expect.poll(() => library.facetRequests.length).toBeGreaterThan(0)
  await page.waitForTimeout(500)
  expect(names(library)).toBe(0)
  await box(page).focus()
  await expect.poll(() => names(library)).toBe(1)
  await box(page).fill('Ben')
  await expect(help(page)).toContainText('People: Ben')
  await box(page).fill('Anna and Ben')
  await box(page).press('Enter')
  await expect.poll(() => param(page, 'pm')).toBe('all')
  // The filters that were there stay.
  expect(param(page, 'type')).toBe('photo')
  await expect.poll(() => loaded(page)).toBe(1)
  expect(names(library)).toBe(1)
})

test('two people of one name are a question, and words can stay text', async ({ page }) => {
  await start(page)
  await page.goto('/')
  await expect.poll(() => loaded(page)).toBe(12)
  await box(page).fill('clara 2024')
  const question = page.getByRole('group', { name: '“clara”: did you mean' })
  await expect(question.getByRole('button', { name: /Clara Berg.*3 photos/ })).toBeVisible()
  await question.getByRole('button', { name: /Clara Holm/ }).click()
  await expect.poll(() => param(page, 'person')).toBe(personId(4))
  expect(param(page, 'y')).toBe('2024')
  await expect.poll(() => loaded(page)).toBe(2)

  await box(page).fill('Anna in Goa')
  await help(page).getByRole('button', { name: 'Use “Anna” as text' }).click()
  await expect(help(page)).not.toContainText('People: Anna')
  await expect(box(page)).toBeFocused()
  await help(page).getByRole('button', { name: 'Filter', exact: true }).click()
  await expect(box(page)).toHaveValue('Anna')
  await expect.poll(() => param(page, 'place')).toBe(GOA)

  // Esc closes the help and leaves the text.
  await box(page).fill('2024')
  await expect(help(page)).toBeVisible()
  await box(page).press('Escape')
  await expect(help(page)).toHaveCount(0)
  await expect(box(page)).toHaveValue('2024')
})

test('favorites are a page, and a way back from it', async ({ page }) => {
  await start(page)
  await page.goto('/')
  await expect.poll(() => loaded(page)).toBe(12)
  await box(page).fill('favorites from 2024')
  await expect(help(page)).toContainText('Favorites')
  await box(page).press('Enter')
  await expect(page).toHaveURL(/\/favorites\?y=2024$/)
  await expect.poll(() => loaded(page)).toBe(1)
  await active(page).getByRole('button', { name: 'Remove Favorites' }).click()
  await expect(page).toHaveURL(/\/\?y=2024$/)
  await expect.poll(() => loaded(page)).toBe(6)
})

test('works without smart search and people: dates and places, and names of files', async ({ page }) => {
  const { ml } = await start(page, { search: { available: false }, people: { available: false } })
  await page.goto('/')
  await expect.poll(() => loaded(page)).toBe(12)
  await box(page).fill('Anna in Paris 2024')
  await expect(help(page)).toContainText('Place: Paris')
  await expect(help(page)).not.toContainText('Anna')
  await box(page).press('Enter')
  await expect(box(page)).toHaveValue('Anna')
  expect(param(page, 'place')).toBe(PARIS)
  await expect(active(page)).toContainText('Year: 2024')
  expect(ml.searches).toHaveLength(0)
})

test('Enter goes on without the names when they do not come', async ({ page }) => {
  await start(page)
  let asked = 0
  await page.route('**/api/facets', (route) => {
    if (route.request().postData() !== '{}') return route.fallback()
    asked++
  })
  await page.goto('/?type=photo')
  await expect.poll(() => loaded(page)).toBe(12)
  await box(page).fill('Anna 2024')
  await box(page).press('Enter')
  await expect(help(page)).toContainText('Reading your search…')
  await expect(box(page)).toHaveValue('Anna')
  expect(param(page, 'y')).toBe('2024')
  expect(param(page, 'person')).toBeNull()
  expect(asked).toBe(1)
})

test('fits a phone, and the dark theme', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 740 })
  await page.emulateMedia({ colorScheme: 'dark' })
  await start(page)
  await page.goto('/')
  await expect.poll(() => loaded(page)).toBe(12)
  await box(page).fill('clara and Anna at the beach last summer in Goa')
  await expect(help(page).getByRole('button', { name: /Clara Holm/ })).toBeVisible()
  await expectNoSeriousViolations(page)
  const wide = () => page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
  expect(await wide()).toBeLessThanOrEqual(0)
  await help(page).getByRole('button', { name: 'Filter', exact: true }).click()
  await expect(active(page)).toContainText('Place: Goa')
  expect(await wide()).toBeLessThanOrEqual(0)
  await expectNoSeriousViolations(page)
})
