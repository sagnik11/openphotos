import { expect as baseExpect, test, type Page } from '@playwright/test'
import { expectNoSeriousViolations } from './a11y'
import { mockServer, newWorld } from './authMock'

// Settings > Keys (OP-067) for a master key that is a secret of the platform, at every step the owner sees, and the
// repair on the error page: readable for everyone, and nothing wider than a phone.

const expect = baseExpect.configure({ timeout: 15_000 })
test.describe.configure({ timeout: 60_000 })

const OLD = '1111111111111111'
const NEW = '2222222222222222'
const has = (keyId: string, nextKeyId: string | null = null) => ({ keyId, nextKeyId, nextProblem: null, seenAt: null })
const ready = {
  status: 'ready',
  message: '',
  masterKeyId: OLD,
  keyFile: null,
  keySource: 'environment',
  kitConfirmedAt: '2026-12-01T10:00:00Z',
  kitReminderDue: false,
  challenge: null,
  rotation: null,
  externalKeys: { api: has(OLD), worker: null },
  previousKeyFilePresent: false,
}
const steps = {
  make: ready,
  confirm: { ...ready, externalKeys: { api: has(OLD, NEW), worker: has(OLD, NEW) } },
  switch: { ...ready, rotation: 'committed', masterKeyId: NEW, externalKeys: { api: has(OLD, NEW), worker: has(OLD, NEW) } },
  finish: { ...ready, rotation: 'committed', masterKeyId: NEW, externalKeys: { api: has(NEW), worker: has(NEW) } },
}

async function check(page: Page) {
  await expectNoSeriousViolations(page)
  const wider = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)
  expect(wider, 'pixels wider than the screen').toBeLessThanOrEqual(0)
}

for (const width of [390, 1280]) {
  test.describe(`${width} pixels wide`, () => {
    test.use({ viewport: { width, height: 844 } })

    for (const [name, status] of Object.entries(steps)) {
      test(`the keys page, step "${name}"`, async ({ page }) => {
        await mockServer(page, newWorld({ sessionUserId: 'u-owner', storage: { provider: 'r2', bucket: 'photos' } }))
        await page.route('**/api/admin/keys', (route) => route.fulfill({ json: status }))
        await page.goto('/admin/keys')
        await expect(page.locator('.rotation-steps [aria-current="step"]')).toBeVisible()
        await check(page)
      })
    }

    test('the repair on the error page', async ({ page }) => {
      await mockServer(page, newWorld())
      await page.route('**/api/health', (route) =>
        route.fulfill({ status: 503, json: { status: 'key_error', version: 'test', code: 'master_key_mismatch', message: `This key (${NEW}) is not the key this instance uses (${OLD}).` } }),
      )
      await page.route('**/api/admin/keys/repair', (route) =>
        route.fulfill({ json: { databaseKeyId: OLD, provider: 'r2', bucket: 'photos', endpoint: null, needsCredentials: true } }),
      )
      await page.goto('/')
      await page.getByRole('button', { name: 'Repair from the bucket' }).click()
      await expect(page.getByRole('button', { name: 'Repair the keys' })).toBeVisible()
      await check(page)
    })
  })
}
