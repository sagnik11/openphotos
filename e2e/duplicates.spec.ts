import { expect as baseExpect, test, type Page, type Route } from '@playwright/test'
import { expectNoSeriousViolations } from './a11y'
import { idOf, makeRow, mockLibrary, type Mock } from './libraryMock'

// Reviewing similar photos (OP-066) against a mocked server: from the sidebar to the Trash and back.

const expect = baseExpect.configure({ timeout: 15_000 })
const json = (route: Route, status: number, body: unknown) =>
  route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) }).catch(() => {})

type Decision = { keep: string[]; trash: string[] }

/** The groups by row number. A decision moves rows in the library's mock, as the server does. */
async function mockDuplicates(page: Page, m: Mock, numbers: number[][]) {
  const decisions: Decision[] = []
  const kept = new Set<string>()
  await page.route(/\/api\/duplicates(\/resolve)?$/, (route) => {
    const request = route.request()
    if (request.method() === 'POST') {
      const body = request.postDataJSON() as Decision
      decisions.push(body)
      if (body.keep.length > 1) for (const id of body.keep) kept.add(id)
      const leaving = m.rows.filter((r) => body.trash.includes(r.id))
      m.rows = m.rows.filter((r) => !leaving.includes(r))
      m.trashed.push(...leaving)
      for (const id of body.trash) m.changed.set(id, ++m.seq)
      return json(route, 200, { count: leaving.length })
    }
    const groups = numbers
      .map((g) => g.map((n) => idOf(n)).filter((id) => m.rows.some((r) => r.id === id)))
      .filter((g) => g.length > 1 && !g.every((id) => kept.has(id)))
    return json(route, 200, { groups, totalGroups: groups.length, totalPhotos: groups.flat().length, compared: m.rows.length, waiting: 2 })
  })
  return decisions
}

const rows = () => [
  makeRow(1, { width: 6000, height: 4000, bytes: 21_000_000 }),
  makeRow(2, { width: 6000, height: 4000, bytes: 24_000_000 }),
  makeRow(3, { width: 1600, height: 1067, bytes: 400_000 }),
  makeRow(4, { favorite: true }),
  makeRow(5),
  makeRow(6),
]

test('keeps the best, moves the others to the Trash after a confirmation, and Undo brings the group back', async ({ page }) => {
  const m = await mockLibrary(page, rows())
  const decisions = await mockDuplicates(page, m, [[1, 2, 3], [4, 5]])
  await page.goto('/')
  await page.getByRole('navigation', { name: 'Library', exact: true }).getByRole('link', { name: 'Similar photos' }).click()
  await expect(page.getByText('2 groups with 5 photos. 2 photos are still being processed and not compared yet.')).toBeVisible()
  const group = page.getByRole('region', { name: /^3 similar photos/ })
  await expect(group.getByRole('checkbox', { name: 'Keep IMG_0002.jpg' })).toBeChecked()
  await expect(group.getByText('Suggested')).toHaveCount(1)
  await expectNoSeriousViolations(page)

  await group.getByRole('button', { name: 'Keep 1, move 2 to Trash' }).click()
  const confirm = page.getByRole('dialog', { name: 'Move 2 photos to Trash?' })
  await expect(confirm.getByRole('button', { name: 'Cancel' })).toBeFocused()
  await expectNoSeriousViolations(page)
  await page.keyboard.press('Escape')
  expect(decisions).toEqual([])
  await group.getByRole('button', { name: 'Keep 1, move 2 to Trash' }).click()
  await confirm.getByRole('button', { name: 'Move to Trash' }).click()

  await expect(page.locator('.toast')).toContainText('Moved 2 photos to Trash')
  await expect(group).toHaveCount(0)
  expect(decisions).toEqual([{ keep: [idOf(2)], trash: [idOf(1), idOf(3)] }])
  // The next group has the focus, so the keyboard goes on from there.
  await expect(page.getByRole('heading', { name: /^2 similar photos/ })).toBeFocused()
  await page.locator('.toast').getByRole('button', { name: 'Undo' }).click()
  await expect(group).toBeVisible()
  expect(m.trashed).toEqual([])
})

test('Keep all removes the group without touching a photo, and it stays away', async ({ page }) => {
  const m = await mockLibrary(page, rows())
  const decisions = await mockDuplicates(page, m, [[4, 5]])
  await page.goto('/duplicates')
  await page.getByRole('button', { name: 'Keep all' }).click()
  await expect(page.getByRole('heading', { name: 'No similar photos to review' })).toBeVisible()
  expect(decisions).toEqual([{ keep: [idOf(4), idOf(5)], trash: [] }])
  await page.reload()
  await expect(page.getByRole('heading', { name: 'No similar photos to review' })).toBeVisible()
  await expectNoSeriousViolations(page)
  expect(m.trashed).toEqual([])
})

for (const [name, size] of [
  ['wide', { width: 1280, height: 800 }],
  ['phone', { width: 375, height: 740 }],
] as const) {
  test(`compares two photos side by side, with the same spot enlarged (${name})`, async ({ page }) => {
    await page.setViewportSize(size)
    const m = await mockLibrary(page, rows())
    await mockDuplicates(page, m, [[1, 2, 3]])
    await page.goto('/duplicates')
    await page.getByRole('button', { name: 'Compare IMG_0001.jpg' }).click()
    const dialog = page.getByRole('dialog', { name: 'Compare' })
    await expect(dialog.getByRole('img')).toHaveCount(2)
    await expect(dialog.getByRole('img').first()).toHaveAttribute('alt', 'IMG_0002')
    await expectNoSeriousViolations(page)
    // Both pictures and both checkboxes are on the screen without scrolling.
    for (const part of [...(await dialog.getByRole('img').all()), ...(await dialog.getByRole('checkbox').all())]) {
      const box = (await part.boundingBox())!
      expect(box.height).toBeGreaterThan(10)
      expect(box.y + box.height).toBeLessThanOrEqual(size.height)
    }

    await dialog.locator('.compare__picture').first().click({ position: { x: 20, y: 20 } })
    await expect(dialog.locator('.is-zoomed')).toHaveCount(2)
    const spots = await dialog.locator('.is-zoomed').evaluateAll((sides) => sides.map((side) => (side as HTMLElement).style.cssText))
    expect(spots[0]).toBe(spots[1])
    await page.keyboard.press('ArrowRight')
    await expect(dialog.getByRole('img').nth(1)).toHaveAttribute('alt', 'IMG_0003')
    await page.keyboard.press('Escape')
    await expect(dialog).toHaveCount(0)
  })
}

test('the page keys work here: F6 goes round the regions, Ctrl+Z undoes', async ({ page }) => {
  const m = await mockLibrary(page, rows())
  await mockDuplicates(page, m, [[1, 2, 3]])
  await page.goto('/duplicates')
  await page.getByRole('button', { name: /^Keep 1, move/ }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Move to Trash' }).click()
  await expect(page.getByText('Moved 2 photos to Trash')).toBeVisible()
  await page.keyboard.press('ControlOrMeta+z')
  await expect(page.getByRole('heading', { name: /^3 similar photos/ })).toBeVisible()

  const at = (region: string) => expect(page.locator(`${region} :focus`)).toHaveCount(1)
  await page.locator('.topbar input').first().focus()
  await page.keyboard.press('F6')
  await at('.content')
  await page.keyboard.press('F6')
  await at('.topbar')
})
