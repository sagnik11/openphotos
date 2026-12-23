import { expect as baseExpect, test, type Page, type Route } from '@playwright/test'
import { expectNoSeriousViolations } from './a11y'
import { loaded, makeRow, mockLibrary } from './libraryMock'

// Smart albums (OP-066) against a mocked server: saving the filter, the live page, changing it, and favorites.

const expect = baseExpect.configure({ timeout: 15_000 })
const json = (route: Route, status: number, body?: unknown) =>
  route.fulfill({ status, contentType: 'application/json', body: body === undefined ? '' : JSON.stringify(body) }).catch(() => {})

type Smart = { id: string; name: string; filter: Record<string, unknown>; sort: string; missingAlbums: string[] }

/** Keeps smart albums as the server does. `fail` refuses the next write. */
async function mockSmart(page: Page, albums: Smart[] = []) {
  const state = { albums, fail: false }
  await page.route(/\/api\/smart-albums(\/[^/]+)?$/, (route) => {
    const request = route.request()
    const method = request.method()
    if (method === 'GET') return json(route, 200, state.albums)
    if (state.fail) {
      state.fail = false
      return json(route, 503, { detail: { code: 'busy', message: 'Busy.' } })
    }
    const at = state.albums.findIndex((a) => request.url().endsWith(`/${a.id}`))
    if (method === 'DELETE') {
      state.albums.splice(at, 1)
      return json(route, 204)
    }
    const body = request.postDataJSON() as Partial<Smart>
    if (method === 'POST') {
      const album = { id: `s${state.albums.length + 1}`, missingAlbums: [], ...(body as Pick<Smart, 'name' | 'filter' | 'sort'>) }
      state.albums.push(album)
      return json(route, 201, album)
    }
    state.albums[at] = { ...state.albums[at]!, ...body }
    return json(route, 200, state.albums[at])
  })
  return state
}

/** Twelve photos, one a month of 2024: 1 to 4 are videos, 1 and 12 are favorites. */
const rows = () =>
  Array.from({ length: 12 }, (_, i) => {
    const n = i + 1
    return makeRow(n, {
      sortKey: `2024-${String(n).padStart(2, '0')}-10T12:00:00.${String(n).padStart(6, '0')}`,
      favorite: n === 1 || n === 12,
      ...(n <= 4 && { kind: 'video', mime: 'video/mp4', fileName: `VID_${n}.mp4`, durationMs: 9000, videoStatus: 'ready' }),
    })
  })

const chips = (page: Page) => page.getByRole('group', { name: 'Active filters' })
const save = (page: Page) => page.getByRole('button', { name: 'Save as smart album' })
const count = (page: Page) => expect.poll(() => loaded(page))

test('saves the filter as a smart album, which takes in new photos on its own', async ({ page }) => {
  const m = await mockLibrary(page, rows())
  const smart = await mockSmart(page)
  await page.goto('/')
  await count(page).toBe(12)
  await expect(save(page)).toHaveCount(0) // nothing to save yet

  await page.goto('/?type=video&sort=name-asc')
  await count(page).toBe(4)
  await save(page).click()
  const dialog = page.getByRole('dialog', { name: 'Save as smart album' })
  await expect(dialog).toContainText('Only you can see it.')
  await expectNoSeriousViolations(page)
  smart.fail = true
  await dialog.getByRole('textbox', { name: 'Album name' }).fill('Clips')
  await dialog.getByRole('button', { name: 'Save' }).click()
  await expect(dialog).toContainText('That could not be saved. Try again.')
  await dialog.getByRole('button', { name: 'Save' }).click()

  await expect(page.getByRole('heading', { level: 1, name: 'Clips' })).toBeVisible()
  await expect(page).toHaveURL(/\/albums\/smart\/s1\?type=video&sort=name-asc$/)
  expect(smart.albums).toEqual([{ id: 's1', name: 'Clips', filter: { kinds: ['video'] }, sort: 'name-asc', missingAlbums: [] }])
  await count(page).toBe(4)
  await expect(save(page)).toHaveCount(0) // it is saved

  const fresh = makeRow(20, { kind: 'video', mime: 'video/mp4', fileName: 'VID_20.mp4', durationMs: 9000, videoStatus: 'ready' })
  m.rows.push(fresh, makeRow(21))
  m.changed.set(fresh.id, ++m.seq)
  await count(page).toBe(5)

  await page.getByRole('link', { name: /Back to|albums/i }).first().click()
  const card = page.getByRole('region', { name: 'Smart albums' }).getByRole('link', { name: /Clips/ })
  await expect(card).toContainText('Type: Video')
  await expectNoSeriousViolations(page)
  await card.click()
  await count(page).toBe(5)
})

test('a change to the filter is only on screen until it is saved', async ({ page }) => {
  await mockLibrary(page, rows())
  const smart = await mockSmart(page, [{ id: 's1', name: 'Clips', filter: { kinds: ['video'] }, sort: 'taken-desc', missingAlbums: [] }])
  // The plain address is enough, and Back does not get stuck on it.
  await page.goto('/albums')
  await page.goto('/albums/smart/s1')
  await expect(page).toHaveURL(/\?type=video$/)
  await count(page).toBe(4)
  await expect(page.getByRole('button', { name: 'Save changes' })).toHaveCount(0)
  await expectNoSeriousViolations(page)

  await chips(page).getByRole('button', { name: 'Clear all' }).click()
  await count(page).toBe(12)
  // An album of everything is no album.
  await expect(page.getByRole('button', { name: 'Undo changes' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Save changes' })).toHaveCount(0)
  await page.getByRole('button', { name: 'Undo changes' }).click()
  await count(page).toBe(4)

  await page.getByRole('toolbar', { name: 'Filters' }).getByRole('button', { name: /^Date/ }).click()
  await page.getByRole('checkbox', { name: /^2024\b/ }).check()
  await page.keyboard.press('Escape')
  await expect(save(page)).toBeVisible() // or a new one, next to this one
  smart.fail = true
  await page.getByRole('button', { name: 'Save changes' }).click()
  await expect(page.getByText('That could not be saved. Try again.')).toBeVisible()
  expect(smart.albums[0]!.filter).toEqual({ kinds: ['video'] })
  await page.getByRole('button', { name: 'Save changes' }).click()
  await expect(page.getByRole('button', { name: 'Save changes' })).toHaveCount(0)
  expect(smart.albums[0]!.filter).toEqual({ years: [2024], kinds: ['video'] })
})

test('a smart album of favorites holds only favorites, on a phone too', async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 740 })
  await mockLibrary(page, rows())
  const smart = await mockSmart(page)
  await page.goto('/favorites?type=video')
  await count(page).toBe(1)
  await save(page).click()
  await page.getByRole('textbox', { name: 'Album name' }).fill('Best clips')
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.getByText('Only your favorites are in it.')).toBeVisible()
  await count(page).toBe(1)
  expect(smart.albums[0]!.filter).toEqual({ kinds: ['video'], favorite: true })
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
})

test('an empty smart album waits for photos', async ({ page }) => {
  await mockLibrary(page, rows())
  await mockSmart(page, [{ id: 's1', name: '2031', filter: { years: [2031] }, sort: 'taken-desc', missingAlbums: [] }])
  await page.goto('/albums/smart/s1')
  await expect(page.getByRole('heading', { name: 'Nothing matches yet' })).toBeVisible()
})

test('the page keys work on a smart album, and going to Photos leaves its search behind', async ({ page }) => {
  await mockLibrary(page, rows())
  await mockSmart(page, [{ id: 's1', name: 'Clips', filter: { q: 'VID' }, sort: 'taken-desc', missingAlbums: [] }])
  await page.goto('/albums/smart/s1')
  await count(page).toBe(4)
  await page.keyboard.press('f')
  await expect(page.locator('[data-facet-trigger]').first()).toBeFocused()
  await page.keyboard.press('F6')
  await expect(page.locator('[role="grid"] :focus')).toHaveCount(1)
  await page.keyboard.press('v')
  await page.keyboard.press('l')
  await expect(page.getByRole('grid')).toHaveAttribute('data-view', 'list')
  // A key typed in the name is a letter, not a command.
  await page.getByRole('button', { name: 'Rename album' }).click()
  const name = page.getByRole('dialog', { name: 'Rename album' }).getByRole('textbox')
  await name.fill('')
  await name.pressSequentially('gpu')
  await expect(name).toHaveValue('gpu')
  await page.keyboard.press('Escape')
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await page.keyboard.press('g')
  await page.keyboard.press('p')
  await count(page).toBe(12)
  expect(new URL(page.url()).searchParams.get('q')).toBeNull()
})
