import { expect as baseExpect, test, type Locator, type Page, type Route } from '@playwright/test'
import { expectNoSeriousViolations } from './a11y'
import { idOf, makeRow, mockLibrary, solidPng, type Mock } from './libraryMock'

// Reviewing similar photos (OP-066) against a mocked server: from the sidebar to the Trash and back.

const expect = baseExpect.configure({ timeout: 15_000 })
const json = (route: Route, status: number, body: unknown) =>
  route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) }).catch(() => {})

type Decision = { keep: string[]; trash: string[] }

/** The groups by row number. A decision moves rows in the library's mock, as the server does. `shots`: with smart search. */
async function mockDuplicates(page: Page, m: Mock, numbers: number[][], shots: number[][] | null = null) {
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
    const waiting = (of: number[][]) => {
      const groups = of
        .map((g) => g.map((n) => idOf(n)).filter((id) => m.rows.some((r) => r.id === id)))
        .filter((g) => g.length > 1 && !g.every((id) => kept.has(id)))
      return { groups, totalGroups: groups.length, totalPhotos: groups.flat().length }
    }
    return json(route, 200, {
      ...waiting(numbers),
      compared: m.rows.length,
      waiting: 2,
      shots: { ...waiting(shots ?? []), state: shots ? 'ready' : 'off', unseen: 0 },
    })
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

/** What each side shows: how wide the picture is on screen, and which part of it is in the middle. */
const views = (dialog: Locator) =>
  dialog.locator('.zoom-stage[data-ready]').evaluateAll((stages) =>
    stages.map((stage) => {
      const box = stage.getBoundingClientRect()
      const picture = stage.querySelector('img')!.getBoundingClientRect()
      return {
        width: picture.width,
        x: (box.left + box.width / 2 - picture.left) / picture.width,
        y: (box.top + box.height / 2 - picture.top) / picture.height,
      }
    }),
  )

async function sameSpot(dialog: Locator) {
  await expect
    .poll(async () => {
      const [a, b] = await views(dialog)
      if (!a || !b) return 'not both are there'
      const apart = Math.max(Math.abs(a.width - b.width) / a.width, Math.abs(a.x - b.x), Math.abs(a.y - b.y))
      return apart < 0.01 ? 'the same' : `${JSON.stringify(a)} ${JSON.stringify(b)}`
    })
    .toBe('the same')
  return (await views(dialog))[0]!
}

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

    await dialog.locator('.zoom-stage').first().dblclick({ position: { x: 40, y: 80 } })
    await expect(dialog.getByRole('button', { name: 'Zoom in' })).toHaveAttribute('aria-pressed', 'true')
    await sameSpot(dialog)
    await expectNoSeriousViolations(page)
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

/** Twelve shots of 24 MP with tiles, and a small copy of one of them. */
const series = () =>
  Array.from({ length: 13 }, (_, i) => {
    const n = i + 1
    return n === 13
      ? makeRow(n, { width: 1500, height: 1000 })
      : makeRow(n, { width: 6000, height: 4000, variants: { original: `o${n}`, thumb: `t${n}`, preview: `p${n}`, tiles: `z${n}` } })
  })

for (const [name, size] of [
  ['wide', { width: 1280, height: 800 }],
  ['phone', { width: 375, height: 740 }],
] as const) {
  test(`a series of similar shots: full size at the same spot of each, and nothing chosen beforehand (${name})`, async ({ page }) => {
    await page.setViewportSize(size)
    const m = await mockLibrary(page, [...series(), makeRow(20), makeRow(21)])
    for (let n = 1; n <= 13; n++) m.previews.set(idOf(n), n === 13 ? solidPng(1500, 1000) : solidPng(2048, 1365))
    const decisions = await mockDuplicates(page, m, [[20, 21]], [Array.from({ length: 13 }, (_, i) => i + 1)])
    await page.goto('/duplicates')
    await page.getByRole('button', { name: 'Go to similar shots' }).click()
    await expect(page.getByRole('heading', { name: 'Similar shots', exact: true })).toBeFocused()
    const group = page.getByRole('region', { name: /^13 similar shots/ })
    await expect(group.getByRole('checkbox', { checked: true })).toHaveCount(0)
    await expect(group.getByRole('button', { name: /to Trash/ })).toHaveCount(0)
    await expectNoSeriousViolations(page)

    await group.getByRole('button', { name: 'Compare IMG_0001.jpg' }).click()
    const dialog = page.getByRole('dialog', { name: 'Compare' })
    await expect(dialog.locator('.zoom-stage[data-ready]')).toHaveCount(2)
    for (const part of [...(await dialog.locator('.zoom-stage').all()), ...(await dialog.getByRole('checkbox').all())]) {
      const box = (await part.boundingBox())!
      expect(box.height).toBeGreaterThan(10)
      expect(box.y + box.height).toBeLessThanOrEqual(size.height)
    }
    expect(m.tileRequests).toEqual([])
    await dialog.getByRole('button', { name: 'Zoom in' }).click()
    // One pixel of the photo on one of the screen, which the preview does not have.
    await expect.poll(async () => Math.round((await sameSpot(dialog)).width)).toBe(6000)
    await expect.poll(() => m.tileRequests.some((tile) => tile.startsWith('13/'))).toBe(true)
    await expect(dialog.locator('canvas.zoom-tiles:visible')).toHaveCount(2)

    // Dragging either side takes the other along.
    const right = (await dialog.locator('.zoom-stage').nth(1).boundingBox())!
    const from = { x: right.x + right.width / 2, y: right.y + right.height / 2 }
    await page.mouse.move(from.x, from.y)
    await page.mouse.down()
    await page.mouse.move(from.x - 60, from.y - 30, { steps: 4 })
    await page.waitForTimeout(150) // held still, so that it does not glide on
    await page.mouse.up()
    await expect.poll(async () => (await sameSpot(dialog)).x).toBeGreaterThan(0.505)
    const spot = await sameSpot(dialog)

    // The next one opens there too, and so does the small copy at the end, just as large.
    await page.keyboard.press('ArrowRight')
    await expect(dialog.getByRole('img').nth(1)).toHaveAttribute('alt', 'IMG_0003')
    const next = await sameSpot(dialog)
    expect(next.x).toBeCloseTo(spot.x, 2)
    await dialog.getByRole('list', { name: 'Photos of this group' }).getByRole('button', { name: /IMG_0013/ }).click()
    await expect(dialog.getByRole('img').nth(1)).toHaveAttribute('alt', 'IMG_0013')
    expect(Math.round((await sameSpot(dialog)).width)).toBe(6000)
    await expectNoSeriousViolations(page)

    // The better one stays from now on.
    await dialog.getByRole('list').getByRole('button', { name: /IMG_0007/ }).click()
    await dialog.getByRole('button', { name: 'Compare with this one' }).click()
    await expect(dialog.getByRole('img').first()).toHaveAttribute('alt', 'IMG_0007')
    await expect(dialog.getByRole('img').nth(1)).toHaveAttribute('alt', 'IMG_0008')
    expect((await sameSpot(dialog)).x).toBeCloseTo(spot.x, 2)
    await dialog.getByRole('checkbox', { name: 'Keep IMG_0007.jpg' }).check()
    await dialog.getByRole('button', { name: 'Done' }).click()
    await group.getByRole('button', { name: 'Keep 1, move 12 to Trash' }).click()
    expect(decisions).toEqual([])
    await page.getByRole('dialog').getByRole('button', { name: 'Move to Trash' }).click()
    await expect(page.locator('.toast')).toContainText('Moved 12 photos to Trash')
    expect(decisions.map((d) => [d.keep, d.trash.length])).toEqual([[[idOf(7)], 12]])
    expect(m.requests.filter((r) => /\/original$/.test(r.path))).toEqual([])
  })
}
