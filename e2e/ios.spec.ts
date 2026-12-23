import { devices, expect, test, type Page } from '@playwright/test'
import { mockServer, newWorld } from './authMock'
import { makeRow, mockLibrary } from './libraryMock'

// The iPhone pass (OP-043): WebKit with an iPhone's size and touch. It cannot stand in for a real iPhone (the photo
// picker, the share sheet, a locked screen); what only a device can show is listed in docs/USER_GUIDE.md.

// `defaultBrowserType` cannot be set here: the other browsers skip these.
const { defaultBrowserType: _, ...iPhone } = devices['iPhone 13']

test.skip(({ browserName }) => browserName !== 'webkit', 'iPhones run WebKit')
test.use(iPhone)

const rows = () => [
  makeRow(4),
  makeRow(3, { kind: 'video', mime: 'video/quicktime', fileName: 'IMG_0003.mov', durationMs: 60_000, videoStatus: 'ready', variants: { original: 'o3', thumb: 't3', preview: 'p3', video: 'v3', poster: 'q3' } }),
  makeRow(2),
  makeRow(1),
]

/** Nothing wider than the screen, and no field small enough for Safari to zoom in on. */
async function fitsThePhone(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0)
  const small = await page.evaluate(() =>
    [...document.querySelectorAll<HTMLElement>('input:not([type=checkbox], [type=radio], [type=file], [type=hidden]), select, textarea')]
      .filter((el) => el.offsetParent !== null && parseFloat(getComputedStyle(el).fontSize) < 16)
      .map((el) => el.outerHTML.slice(0, 80)),
  )
  expect(small).toEqual([])
}

/** The share sheet, as Safari behaves: `refuse` calls come too long after the tap. */
async function shareSheet(page: Page, refuse: number) {
  await page.addInitScript((refusals) => {
    const shared: string[] = []
    let left = refusals
    Object.assign(window, { shared })
    Object.defineProperty(navigator, 'canShare', { configurable: true, value: () => true })
    Object.defineProperty(navigator, 'share', {
      configurable: true,
      value: async (data: ShareData) => {
        if (left-- > 0) throw new DOMException('no tap', 'NotAllowedError')
        shared.push(data.files![0]!.name)
      },
    })
  }, refuse)
}
const shared = (page: Page) => page.evaluate(() => (window as unknown as { shared: string[] }).shared)

async function openPhoto(page: Page, name: string) {
  await page.getByRole('gridcell', { name: new RegExp(name) }).locator('.photo-open').tap()
  await expect(page.getByRole('dialog', { name })).toBeVisible()
}

test('the invite link from an email opens a form that fits the phone', async ({ page }) => {
  await mockServer(page, newWorld())
  await page.goto('/invite#secret-token')
  await expect(page.getByLabel('Email')).toBeVisible()
  await fitsThePhone(page)
})

test('the pages fit the phone, and Upload offers the photo library for several files', async ({ page }) => {
  await mockLibrary(page, rows())
  for (const url of ['/albums', '/trash', '/account', '/']) {
    await page.goto(url)
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
    await fitsThePhone(page)
  }
  const chooser = page.waitForEvent('filechooser')
  await page.getByRole('button', { name: 'Upload', exact: true }).tap()
  await page.getByRole('menuitem', { name: 'Upload files' }).tap()
  const input = (await chooser).element()
  expect((await chooser).isMultiple()).toBe(true)
  // `capture` would open the camera instead of the library.
  expect(await input.getAttribute('capture')).toBeNull()
  const accept = (await input.getAttribute('accept'))!.split(',')
  expect(accept).toEqual(expect.arrayContaining(['image/*', 'video/*', '.heic', '.mov']))
})

test('a video plays in the page', async ({ page }) => {
  await mockLibrary(page, rows())
  await page.goto('/')
  await openPhoto(page, 'IMG_0003')
  // Without `playsinline` iPhones take the whole screen over.
  await expect(page.locator('video')).toHaveAttribute('playsinline', '')
  await expect(page.locator('video')).toHaveAttribute('controls', '')
})

test('Share asks for a second tap when the file took too long for the first', async ({ page }) => {
  await shareSheet(page, 1)
  await mockLibrary(page, rows())
  await page.goto('/')
  await openPhoto(page, 'IMG_0004')
  await page.getByRole('button', { name: 'Share', exact: true }).tap()
  const ask = page.getByRole('dialog', { name: 'Share' })
  await expect(ask).toContainText('IMG_0004 is ready.')
  await fitsThePhone(page)
  await ask.getByRole('button', { name: 'Save or share' }).tap()
  await expect(ask).toHaveCount(0)
  expect(await shared(page)).toEqual(['IMG_0004.jpg'])
  // The photo is still open.
  await expect(page.getByRole('dialog', { name: 'IMG_0004' })).toBeVisible()
})

test('a file that takes a while says so, and can be given up', async ({ page }) => {
  await shareSheet(page, 0)
  await mockLibrary(page, rows())
  // The original never arrives.
  await page.route(/\/original/, () => {})
  await page.goto('/')
  await openPhoto(page, 'IMG_0004')
  await page.getByRole('button', { name: 'Share', exact: true }).tap()
  const ask = page.getByRole('dialog', { name: 'Share' })
  await expect(ask).toContainText('Getting IMG_0004 ready')
  await ask.getByRole('button', { name: 'Cancel' }).tap()
  await expect(ask).toHaveCount(0)
  expect(await shared(page)).toEqual([])
  await expect(page.getByRole('dialog', { name: 'IMG_0004' })).toBeVisible()
})
