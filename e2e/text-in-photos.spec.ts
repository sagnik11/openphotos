import { expect as baseExpect, test, type Page } from '@playwright/test'
import { expectNoSeriousViolations } from './a11y'
import { idOf, loaded, makeRow, mockLibrary, tiles } from './libraryMock'
import { mockMl } from './mlMock'

// Text in photos against a mocked server: found in a group of its own, read in the info panel, and the owner's switch.

const expect = baseExpect.configure({ timeout: 15_000 })

async function start(page: Page, options: Parameters<typeof mockMl>[2] = {}) {
  const rows = Array.from({ length: 6 }, (_, i) =>
    makeRow(i + 1, { sortKey: `2024-03-0${i + 1}T10:00:00.000000`, ...(i === 4 && { fileName: 'invoice.jpg' }), ...(i === 5 && { mine: false, ownerName: 'Ben' }) }),
  )
  const library = await mockLibrary(page, rows, { role: options.owner === false ? 'member' : 'owner' })
  const ml = await mockMl(page, library, { text: { available: true }, ...options })
  ml.shows.set(idOf(2), ['invoice'])
  ml.shows.set(idOf(1), ['paper', 'invoice'])
  ml.written.set(idOf(3), 'INVOICE 4711\nTotal 12.50')
  return { library, ml }
}

const box = (page: Page) => page.getByRole('textbox', { name: 'Search photos' })
// Open by default on a screen as wide as these. The key `i` would close it, if the viewer is there already to hear it.
const panel = (page: Page) => page.getByRole('dialog').getByRole('region', { name: 'Info' })
const group = (page: Page, name: string) => page.getByRole('rowheader', { name })

test('text in a photo is found between the best and the weaker matches', async ({ page }) => {
  await start(page)
  await page.goto('/')
  await expect(box(page)).toHaveAttribute('placeholder', /dog on a beach/)
  await box(page).fill('invoice')
  await box(page).press('Enter')
  for (const name of ['Best matches', 'Text in photo', 'Weaker matches']) await expect(group(page, name)).toBeVisible()
  await expect.poll(() => loaded(page)).toBe(4)
  const tops = await Promise.all(['Best matches', 'Text in photo', 'Weaker matches'].map(async (n) => (await group(page, n).boundingBox())!.y))
  expect(tops).toEqual([...tops].sort((a, b) => a - b))
  await expectNoSeriousViolations(page)
})

test('it works without the search by description', async ({ page }) => {
  const { ml } = await start(page, { search: { available: false, state: 'off' } })
  await page.goto('/')
  await expect(box(page)).toHaveAttribute('placeholder', 'Search names, albums and text in photos')
  await box(page).fill('4711')
  await box(page).press('Enter')
  await expect(group(page, 'Text in photo')).toBeVisible()
  await expect.poll(() => loaded(page)).toBe(1)
  expect(ml.searches).toEqual([{ text: '4711', filter: {}, limit: 200 }])
  // Nothing is compared, so nothing can be alike.
  await tiles(page).first().click()
  await expect(panel(page).getByRole('heading', { name: 'Text in photo' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'More like this' })).toHaveCount(0)
})

test('once more text has been read, the search can be repeated', async ({ page }) => {
  await page.clock.install()
  const { ml } = await start(page, { text: { available: true, state: 'indexing', done: 2, total: 6 } })
  ml.written.clear()
  await page.goto('/?q=4711')
  await expect(page.getByText('Still reading the text in your photos: 2 of 6.')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Search again' })).toHaveCount(0)
  ml.written.set(idOf(3), 'INVOICE 4711')
  Object.assign(ml.text, { done: 6, state: 'idle' })
  await page.clock.fastForward(16_000)
  await page.getByRole('button', { name: 'Search again' }).click()
  await expect(group(page, 'Text in photo')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Search again' })).toHaveCount(0)
})

test('the info panel shows the text of the own photos, to copy', async ({ page }) => {
  await page.addInitScript(() => {
    Object.defineProperty(navigator, 'clipboard', { value: { writeText: async (text: string) => void ((window as unknown as { copied: string }).copied = text) } })
  })
  await start(page)
  const asked: string[] = []
  page.on('request', (r) => r.url().endsWith('/text') && asked.push(r.url().split('/').at(-2)!))
  await page.goto(`/?open=${idOf(3)}`)
  await expect(panel(page)).toBeVisible()
  const text = page.getByRole('group', { name: 'Text in photo' })
  await expect(text).toHaveText(/INVOICE 4711\s+Total 12\.50/)
  await expectNoSeriousViolations(page)
  await text.press('End') // its end, not the last photo
  await expect(text).toBeVisible()
  await expect(page).toHaveURL(new RegExp(idOf(3)))
  await page.getByRole('button', { name: 'Copy text' }).click()
  await expect(page.getByText('Copied')).toBeVisible()
  expect(await page.evaluate(() => (window as unknown as { copied: string }).copied)).toBe('INVOICE 4711\nTotal 12.50')

  // A photo without text says nothing about it, and that of somebody else is not asked about.
  await page.goto(`/?open=${idOf(4)}`)
  await expect(panel(page)).toBeVisible()
  await expect.poll(() => asked).toContain(idOf(4))
  await expect(page.getByRole('heading', { name: 'Text in photo' })).toHaveCount(0)
  await page.goto(`/?open=${idOf(6)}`)
  await expect(panel(page).getByText('Ben').first()).toBeVisible()
  expect(asked).not.toContain(idOf(6))
})

test('the owner turns it on, sees how far it is, and deletes it', async ({ page }) => {
  const { ml } = await start(page, { text: { available: true, on: false, state: 'off' } })
  ml.deleted = { faces: 0, people: 0, pictures: 0, vectors: 3 }
  await page.goto('/account')
  const toggle = page.getByRole('switch', { name: 'Text in photos' })
  await expect(toggle).not.toBeChecked()
  Object.assign(ml.text, { done: 4, total: 6 })
  await toggle.click()
  await expect(toggle).toBeChecked()
  await expect(page.getByText('4 of 6 photos')).toBeVisible()
  expect(ml.sent.at(-1)).toEqual({ what: 'PUT /api/ml/server', body: { text: true } })
  await expectNoSeriousViolations(page)

  await page.getByRole('button', { name: 'Delete text in photos' }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Delete' }).click()
  await expect(page.getByText('the text of 3 photos')).toBeVisible()
  expect(ml.sent.at(-1)?.what).toBe('POST /api/ml/text/delete')
  await page.getByRole('button', { name: 'Done' }).click()
  await expect(toggle).not.toBeChecked()
})

test('a member hears of it only once it is on, and has no switch', async ({ page }) => {
  const { ml } = await start(page, { owner: false, text: { available: true, state: 'off' } })
  await page.goto('/account')
  await expect(page.getByRole('heading', { name: 'Search by description' })).toBeVisible()
  await expect(page.getByText('Text in photos')).toHaveCount(0)
  ml.text.state = 'idle'
  await page.reload()
  await expect(page.getByRole('heading', { name: 'Text in photos' })).toBeVisible()
  await expect(page.getByRole('switch', { name: 'Text in photos' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Delete text in photos' })).toHaveCount(0)
})
