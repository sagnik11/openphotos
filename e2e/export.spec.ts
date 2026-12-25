import { expect, test, type Page, type Route } from '@playwright/test'
import { expectNoSeriousViolations } from './a11y'
import { idOf, makeRow, mockLibrary } from './libraryMock'
import { mockMl } from './mlMock'

// Exporting (OP-064) against a mocked server: what the page says before it starts, parts saved into a folder and
// through the browser, and failures halfway. The contract is server/README.md, "Export".

type Part = { part: number; firstId: string; lastId: string; files: number; bytes: number }
type Mocked = {
  plans: Record<string, unknown>[]
  links: { part: number; leaveOut: string[]; includePeople: boolean; includeText: boolean; assetIds?: string[]; albumId?: string }[]
  /** What the next downloads of a part send: how many of its 1000 bytes. Default: all. */
  cut: Map<number, number[]>
  /** The photo that stops a part until it is left out. */
  damaged: Map<number, { assetId: string; fileName: string }>
  progress: 'sent' | 'stopped'
}

const PART = 1000
const json = (route: Route, status: number, body: unknown) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) })

async function mockExports(page: Page, parts = 3, over: Record<string, unknown> = {}): Promise<Mocked> {
  const m: Mocked = { plans: [], links: [], cut: new Map(), damaged: new Map(), progress: 'sent' }
  await page.route('**/api/exports/**', async (route) => {
    const request = route.request()
    const path = new URL(request.url()).pathname
    if (path === '/api/exports/plan') {
      m.plans.push(request.postDataJSON() as Record<string, unknown>)
      const list: Part[] = Array.from({ length: parts }, (_, i) => ({ part: i + 1, firstId: idOf(i), lastId: idOf(i), files: 10, bytes: 900 }))
      return json(route, 200, { exportId: idOf(99), started: '2026-12-22', parts: list, files: parts * 10, bytes: parts * 900, albums: 2, leftOut: 0, missing: 0, ...over })
    }
    if (path === '/api/exports/links') {
      const body = request.postDataJSON() as Mocked['links'][number]
      m.links.push(body)
      return json(route, 201, {
        url: `/api/exports/token-${body.part}-${m.links.length}?part=${body.part}`,
        expiresAt: '2026-12-22T10:05:00Z',
        fileName: `OpenPhotos export 2026-12-22 part ${body.part} of ${parts}.zip`,
        files: 10,
        bytes: PART,
      })
    }
    const [, part] = /token-(\d+)-/.exec(path)!
    const number = Number(part)
    const problem = m.links.findLast((l) => l.part === number)!.leaveOut.length ? undefined : m.damaged.get(number)
    if (path.endsWith('/progress')) {
      const stopped = problem !== undefined || m.progress === 'stopped'
      return json(route, 200, { state: stopped ? 'stopped' : 'sent', sent: stopped ? 400 : PART, total: PART, problem: problem ?? null })
    }
    const size = problem ? 400 : (m.cut.get(number)?.shift() ?? PART)
    return route.fulfill({
      status: 200,
      contentType: 'application/zip',
      headers: { 'content-disposition': `attachment; filename="part-${number}.zip"` },
      body: Buffer.alloc(size, number),
    })
  })
  return m
}

/** The folder picker answers with a folder of the browser's own private file system. */
async function withFolder(page: Page) {
  await page.addInitScript(() => {
    Object.assign(window, { showDirectoryPicker: async () => (await navigator.storage.getDirectory()).getDirectoryHandle('export', { create: true }) })
  })
}
async function saved(page: Page): Promise<Record<string, number>> {
  return page.evaluate(async () => {
    const folder = await (await navigator.storage.getDirectory()).getDirectoryHandle('export', { create: true })
    const out: Record<string, number> = {}
    const entries = (folder as unknown as { entries: () => AsyncIterable<[string, FileSystemFileHandle]> }).entries()
    for await (const [name, file] of entries) out[name] = (await file.getFile()).size
    return out
  })
}
const withoutFolder = (page: Page) => page.addInitScript(() => void Reflect.deleteProperty(window, 'showDirectoryPicker'))
const part = (page: Page, n: number) => page.getByRole('listitem').filter({ hasText: `Part ${n} of` })
const zip = (n: number, of = 3) => `OpenPhotos export 2026-12-22 part ${n} of ${of}.zip`

test('from the Account page: what is included, the size, the privacy note and another part size', async ({ page }) => {
  await mockLibrary(page, [makeRow(1)])
  const m = await mockExports(page, 3, { leftOut: 2 })
  await page.goto('/account')
  await page.getByRole('link', { name: 'Export everything' }).click()
  await expect(page.getByRole('heading', { level: 1, name: 'Export your library' })).toBeVisible()
  await expect(page.getByText('Photos that belong to other people')).toBeVisible()
  await expect(page.getByText('The export is not encrypted.')).toBeVisible()
  await expect(page.getByText('30 files, 2.7 kB, 2 albums')).toBeVisible()
  await expect(page.getByText('3 ZIP files.')).toBeVisible()
  await expect(page.getByText('2 photos of other people are left out.')).toBeVisible()
  await expect(page.getByText('about 7 minutes at 20 Mbit/s')).toBeVisible()
  await expectNoSeriousViolations(page)
  await page.getByLabel('Size of each part').selectOption('4000000000')
  await expect(page.getByText('a part that breaks off starts again')).toBeVisible()
  await expect.poll(() => m.plans.map((p) => p.partBytes)).toEqual([1_000_000_000, 4_000_000_000])
})

test('names of people: off by default, and only offered while people is on', async ({ page }) => {
  await withoutFolder(page)
  const library = await mockLibrary(page, [makeRow(1)])
  const ml = await mockMl(page, library, { people: { available: true } })
  const m = await mockExports(page, 1)
  await page.goto('/export')
  const names = page.getByRole('checkbox', { name: 'Include the names of people' })
  await expect(names).not.toBeChecked()
  await expect(names).toHaveAccessibleDescription(/only people you have named and not hidden/)
  await expectNoSeriousViolations(page)
  await page.getByRole('button', { name: 'Start downloading' }).click()
  await expect.poll(() => m.links.map((l) => l.includePeople)).toEqual([false])
  await page.getByRole('button', { name: 'New export' }).click()
  await names.check()
  await page.getByRole('button', { name: 'Start downloading' }).click()
  await expect.poll(() => m.links.map((l) => l.includePeople)).toEqual([false, true])

  Object.assign(ml.people, { on: false, state: 'off' })
  await page.goto('/export')
  await page.getByRole('button', { name: 'New export' }).click()
  await expect(page.getByRole('button', { name: 'Start downloading' })).toBeVisible()
  await expect(names).toHaveCount(0)
})

test('text in photos: off by default, and only offered while it is read', async ({ page }) => {
  await withoutFolder(page)
  const library = await mockLibrary(page, [makeRow(1)])
  await mockMl(page, library, { text: { available: true } })
  const m = await mockExports(page, 1)
  await page.goto('/export')
  const text = page.getByRole('checkbox', { name: 'Include the text in photos' })
  await expect(text).not.toBeChecked()
  await expect(text).toHaveAccessibleDescription(/bank details/)
  await text.check()
  await page.getByRole('button', { name: 'Start downloading' }).click()
  await expect.poll(() => m.links.map((l) => [l.includePeople, l.includeText])).toEqual([[false, true]])
})

test.describe('into a folder', () => {
  test.skip(({ browserName }) => browserName !== 'chromium', 'only Chromium has the folder picker')

  test('saves every part, tries a broken one again, and downloads one again on request', async ({ page }) => {
    await withFolder(page)
    await mockLibrary(page, [makeRow(1)])
    const m = await mockExports(page)
    m.cut.set(2, [300])
    await page.goto('/export')
    await page.getByRole('button', { name: 'Choose a folder and start' }).click()
    await expect(part(page, 2)).toContainText('The connection broke off. Trying again soon…')
    await expect(page.getByText('All 3 parts are saved.')).toBeVisible({ timeout: 15_000 })
    expect(m.links.map((l) => l.part)).toEqual([1, 2, 2, 3])
    expect(await saved(page)).toEqual({ [zip(1)]: PART, [zip(2)]: PART, [zip(3)]: PART })
    await expectNoSeriousViolations(page)

    await page.getByRole('button', { name: 'Download again: Part 3 of 3' }).click()
    await expect.poll(() => m.links.length).toBe(5)
    await expect(page.getByText('All 3 parts are saved.')).toBeVisible()
    expect(Object.keys(await saved(page))).toHaveLength(3)
  })

  test('says which part failed and why, goes on with the others, and can leave the damaged photo out', async ({ page }) => {
    await withFolder(page)
    await mockLibrary(page, [makeRow(1)])
    const m = await mockExports(page)
    m.damaged.set(2, { assetId: idOf(7), fileName: 'IMG_0007.CR3' })
    await page.goto('/export')
    await page.getByRole('button', { name: 'Choose a folder and start' }).click()
    await expect(page.getByText('2 of 3 parts done, 1 failed')).toBeVisible()
    await expect(part(page, 2)).toContainText('Failed: the file of IMG_0007.CR3 cannot be read from your storage.')
    await expect(part(page, 3)).toContainText(`Saved and complete: ${zip(3)}`)
    expect(await saved(page)).toEqual({ [zip(1)]: PART, [zip(3)]: PART })
    await expectNoSeriousViolations(page)

    await page.reload()
    await expect(page.getByText('2 of 3 parts done, 1 failed')).toBeVisible()
    await part(page, 2).getByRole('button', { name: /^Leave it out/ }).click()
    await expect(page.getByText('All 3 parts are saved.')).toBeVisible()
    await expect(part(page, 2)).toContainText('Without 1 damaged photo')
    expect(m.links.at(-1)).toMatchObject({ part: 2, leaveOut: [idOf(7)] })
    expect(m.links).toHaveLength(4)
  })
})

test('through the browser’s downloads: one after another, and a broken one is said to have failed', async ({ page }) => {
  await withoutFolder(page)
  await mockLibrary(page, [makeRow(1)])
  const m = await mockExports(page, 2)
  await page.goto('/export')
  await expect(page.getByText('The parts go to your browser’s downloads')).toBeVisible()
  await page.getByRole('button', { name: 'Start downloading' }).click()
  await expect(page.getByText('All 2 parts were sent to your browser.')).toBeVisible({ timeout: 15_000 })
  await expect(page.getByText('Check in your browser’s downloads that every part finished.')).toBeVisible()
  expect(m.links.map((l) => l.part)).toEqual([1, 2])

  m.progress = 'stopped'
  await page.getByRole('button', { name: 'Download again: Part 1 of 2' }).click()
  await expect(part(page, 1)).toContainText('Failed: the connection broke off.', { timeout: 20_000 })
  await expect(page.getByText('1 of 2 parts done, 1 failed')).toBeVisible()
})

test('a selection and an album are exported on their own', async ({ page }) => {
  const library = await mockLibrary(page, [makeRow(1), makeRow(2), makeRow(3)])
  library.albums.push({ id: 'al1', name: 'Goa', members: new Set([idOf(1)]) })
  const m = await mockExports(page, 1)
  await page.goto('/')
  await page.getByRole('gridcell', { name: /^IMG_0003 / }).focus()
  await page.keyboard.press('Space')
  await page.getByRole('toolbar', { name: 'Selection actions' }).getByRole('button', { name: 'Export' }).click()
  await expect(page.getByRole('heading', { name: 'Selected photos' })).toBeVisible()
  await expect.poll(() => m.plans.at(-1)).toMatchObject({ assetIds: [idOf(3)] })

  await page.goto('/albums/al1')
  await page.getByRole('link', { name: 'Export' }).click()
  await expect(page.getByRole('heading', { name: 'Album Goa' })).toBeVisible()
  await expect.poll(() => m.plans.at(-1)).toMatchObject({ albumId: 'al1' })
})

test('when the size cannot be worked out, it says so and tries again', async ({ page }) => {
  await mockLibrary(page, [makeRow(1)])
  await mockExports(page, 1)
  let fail = true
  await page.route('**/api/exports/plan', (route) => (fail ? json(route, 503, { detail: { code: 'x', message: 'x' } }) : route.fallback()))
  await page.goto('/export')
  await expect(page.getByRole('alert')).toBeVisible()
  await expect(page.getByRole('button', { name: /Start downloading|Choose a folder/ })).toBeDisabled()
  fail = false
  await page.getByRole('button', { name: 'Try again' }).click()
  await expect(page.getByText('One ZIP file.')).toBeVisible()
})
