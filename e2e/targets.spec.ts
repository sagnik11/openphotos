import { expect as baseExpect, test, type Page } from '@playwright/test'
import { mockServer, newWorld } from './authMock'
import { idOf, loaded, makeRow, mockLibrary } from './libraryMock'

// Touch targets (OP-040, B19): on a touch screen every control answers over at least 44 by 44 pixels, whether it is
// drawn that large or its hit area reaches past what is drawn (a `::after` with a negative inset).

const expect = baseExpect.configure({ timeout: 15_000 })
test.describe.configure({ timeout: 90_000 })
test.use({ viewport: { width: 390, height: 844 }, hasTouch: true })

/** The controls on screen that are smaller than 44px either way, as "name width×height". */
const tooSmall = (page: Page) =>
  page.evaluate(() => {
    const controls = 'a[href], button, input:not([type="file"]), select, [role="checkbox"], [role="radio"], [role="switch"], [role="slider"]'
    const scope = document.querySelector('dialog[open]') ?? document.body
    const found: string[] = []
    for (const el of scope.querySelectorAll<HTMLElement>(controls)) {
      if (!el.checkVisibility({ visibilityProperty: true, opacityProperty: true })) continue
      // A link in a sentence is as tall as its line (WCAG's exception).
      if (el.matches('p a')) continue
      // The name in a list row opens what the row opens; a camera there takes no taps on a phone.
      if (el.matches('.list-name') || getComputedStyle(el).pointerEvents === 'none') continue
      // Out of sight until focused (the skip link to the shortcuts), or out of sight altogether.
      let box = el.getBoundingClientRect()
      if (box.width <= 2 || box.height <= 2 || el.closest('.sr-only')) continue
      // A field inside its label is as large as the label.
      const label = el.matches('input') ? el.closest('label') : null
      if (label) box = label.getBoundingClientRect()
      const after = getComputedStyle(el, '::after')
      const reach = (side: string) => (after.content !== 'none' && after.position === 'absolute' ? Math.max(0, -parseFloat(side) || 0) : 0)
      const width = box.width + reach(after.left) + reach(after.right)
      const height = box.height + reach(after.top) + reach(after.bottom)
      if (width < 43.5 || height < 43.5) {
        const name = el.getAttribute('aria-label') ?? el.textContent?.trim().slice(0, 30)
        found.push(`${el.tagName.toLowerCase()}.${el.className} "${name}" ${Math.round(width)}×${Math.round(height)}`)
      }
    }
    return found
  })

test('every control has a 44px target: the grid in its views, the selection, filters, the viewer and the shortcut list', async ({ page }) => {
  const camera = { cameraMake: 'Canon', cameraModel: 'EOS R5' }
  await mockLibrary(
    page,
    Array.from({ length: 12 }, (_, i) => makeRow(i + 1, camera)),
  )
  await page.goto('/')
  await expect.poll(() => loaded(page)).toBe(12)
  const check = async (where: string) => expect.soft(await tooSmall(page), where).toEqual([])
  await check('timeline')
  await page.getByRole('checkbox', { name: /^Select IMG_0012/ }).tap()
  await check('selection')
  await page.getByRole('button', { name: 'Clear selection' }).tap()

  await page.getByRole('button', { name: /^Filters/ }).tap()
  await expect(page.getByRole('dialog')).toBeVisible()
  await check('filter sheet')
  await page.getByRole('dialog').getByRole('checkbox', { name: /^Photo/ }).tap()
  await page.getByRole('button', { name: 'Close filters' }).tap()
  await check('chips')

  for (const view of ['list', 'bento']) {
    await page.goto(`/?view=${view}`)
    await expect.poll(() => loaded(page)).toBe(12)
    await check(view)
  }

  await page.goto('/')
  await page.getByRole('radio', { name: 'Year' }).tap()
  await expect(page.getByRole('grid')).toHaveClass(/timeline--year/)
  await check('year')

  await page.getByRole('button', { name: /^Open IMG_0012/ }).tap()
  await expect(page.getByRole('dialog')).toBeVisible()
  await check('viewer')
  await page.keyboard.press('Escape')

  for (const path of ['/albums', '/trash', '/places', '/map']) {
    await page.goto(path)
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
    await check(path)
  }

  await page.goto('/')
  await expect.poll(() => loaded(page)).toBe(12)
  await page.keyboard.press('?')
  await expect(page.getByRole('dialog')).toBeVisible()
  await check('shortcuts')
})

test('every control has a 44px target: an album, its dialogs, a full Trash and the account page', async ({ page }) => {
  const mock = await mockLibrary(
    page,
    Array.from({ length: 6 }, (_, i) => makeRow(i + 1)),
  )
  mock.albums.push({ id: 'al1', name: 'Goa', members: new Set(mock.rows.slice(0, 3).map((r) => r.id)) })
  mock.trashed.push(makeRow(20))
  const check = async (where: string) => expect.soft(await tooSmall(page), where).toEqual([])

  await page.goto('/albums')
  await expect(page.getByRole('link', { name: /Goa/ }).first()).toBeVisible()
  await check('albums')
  await page.goto('/albums/al1')
  await expect.poll(() => loaded(page)).toBe(3)
  await check('album')
  await page.getByRole('button', { name: 'Share' }).tap()
  await expect(page.getByRole('dialog')).toBeVisible()
  await check('share dialog')
  await page.goto('/trash')
  await expect.poll(() => loaded(page)).toBe(1)
  await check('trash')
})

test('every control has a 44px target: similar photos with their dialogs, and smart albums', async ({ page }) => {
  await mockLibrary(
    page,
    Array.from({ length: 4 }, (_, i) => makeRow(i + 1)),
  )
  await page.route('**/api/duplicates', (route) =>
    route.fulfill({ json: { groups: [[idOf(1), idOf(2), idOf(3)]], totalGroups: 1, totalPhotos: 3, compared: 4, waiting: 0 } }),
  )
  await page.route('**/api/smart-albums', (route) =>
    route.fulfill({ json: [{ id: 's1', name: 'Clips', filter: { kinds: ['photo'] }, sort: 'taken-desc', missingAlbums: [] }] }),
  )
  const check = async (where: string) => expect.soft(await tooSmall(page), where).toEqual([])

  await page.goto('/duplicates')
  await expect(page.getByRole('checkbox').first()).toBeVisible()
  await check('similar photos')
  await page.getByRole('button', { name: /^Compare/ }).first().tap()
  await expect(page.getByRole('dialog')).toBeVisible()
  await check('compare')
  await page.keyboard.press('Escape')
  await page.getByRole('button', { name: 'Keep 1, move 2 to Trash' }).tap()
  await expect(page.getByRole('dialog')).toBeVisible()
  await check('confirmation')

  await page.goto('/albums')
  await expect(page.getByRole('link', { name: /Clips/ })).toBeVisible()
  await check('smart albums')
  await page.goto('/albums/smart/s1?type=photo&orient=landscape')
  await expect.poll(() => loaded(page)).toBe(4)
  await expect(page.getByRole('button', { name: 'Save changes' })).toBeVisible()
  await check('a changed smart album')
  await page.getByRole('button', { name: 'Save as smart album' }).tap()
  await expect(page.getByRole('dialog')).toBeVisible()
  await check('save dialog')
})

test('every control has a 44px target: the account page', async ({ page }) => {
  await mockServer(page, newWorld({ sessionUserId: 'u-owner' }))
  await page.goto('/account')
  await expect(page.getByText('This device', { exact: true })).toBeVisible()
  expect(await tooSmall(page)).toEqual([])
})

test('every control has a 44px target: a forgotten password, and mail for the owner', async ({ page }) => {
  const world = await mockServer(page, newWorld())
  await page.goto('/sign-in')
  await expect(page.getByRole('link', { name: 'Forgot password?' })).toBeVisible()
  expect(await tooSmall(page)).toEqual([])
  await page.goto('/forgot-password')
  await expect(page.getByRole('link', { name: 'How to set up mail' })).toBeVisible()
  expect(await tooSmall(page)).toEqual([])
  world.mail = { test: { status: 'sent' } }
  await page.reload()
  await expect(page.getByLabel('Email')).toBeVisible()
  expect(await tooSmall(page)).toEqual([])
  world.sessionUserId = 'u-owner'
  await page.goto('/admin/users')
  await expect(page.getByRole('button', { name: 'Send a test mail' })).toBeVisible()
  expect(await tooSmall(page)).toEqual([])
})
