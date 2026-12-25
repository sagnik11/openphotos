import { expect, test, type Page } from '@playwright/test'
import { expectNoSeriousViolations } from './a11y'
import { mockServer, newWorld } from './authMock'

// Connected apps (docs/design/connecting-agents.md) in the browser, against a mocked server: the question at /connect
// and the section on the Account page, each checked with axe. The real sign-in with a real MCP client is in e2e-stack.

const QUERY = 'response_type=code&client_id=https%3A%2F%2Fclaude.ai%2Fc&scope=photos.read&sig=abc'
const CLAUDE = { name: 'Claude', site: 'claude.ai', known: true, sendsTo: 'claude.ai', permissions: ['photos.read', 'photos.organise'], stays: true }

async function server(page: Page, asking: object = {}, permissions = ['photos.read'], signedIn = true) {
  const world = await mockServer(page, newWorld({ sessionUserId: signedIn ? 'u-owner' : null }))
  const agents = {
    available: true,
    on: true,
    url: 'https://photos.example.test/mcp',
    permissions,
    connections: [
      { id: 'c1', name: 'Claude', site: 'claude.ai', known: true, permissions: ['photos.read'], connectedAt: '2026-12-25T10:00:00Z', lastUsedAt: '2026-12-25T11:00:00Z' },
      { id: 'c2', name: 'x'.repeat(60), site: 'apps.example.com', known: false, permissions: ['photos.read'], connectedAt: '2026-12-25T10:00:00Z', lastUsedAt: null },
    ],
  }
  await page.route('**/api/agents', (route) => route.fulfill({ json: agents }))
  await page.route('**/api/auth/connect/inspect', (route) => route.fulfill({ json: { ...CLAUDE, ...asking } }))
  await page.route('**/api/auth/oauth2/consent', (route) => route.fulfill({ json: { redirect: true, url: `${new URL(page.url()).origin}/offline.html?code=c` } }))
  // The service answers 302, which WebKit does not take from a mock.
  await page.route('**/api/auth/oauth2/authorize?*', (route) => route.fulfill({ contentType: 'text/html', body: `<script>location.replace('/connect?${QUERY}')</script>` }))
  return world
}

const fits = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)

test('somebody who is not signed in signs in, is asked, and goes back to the app', async ({ page }) => {
  await server(page, {}, ['photos.read'], false)
  await page.goto('/connect?response_type=code&client_id=https%3A%2F%2Fclaude.ai%2Fc')
  await page.getByLabel('Email').fill('olive@example.com')
  await page.getByLabel('Password').fill('correct horse battery')
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await expect(page.getByRole('heading', { level: 1, name: 'Connect Claude to your photos?' })).toBeVisible()
  await expect(page.getByText('sent to Anthropic, the company behind Claude')).toBeVisible()
  await expectNoSeriousViolations(page)
  await page.getByRole('button', { name: 'Connect', exact: true }).click()
  await expect(page).toHaveURL(/\/offline\.html\?code=c$/)
})

test('an unknown app with a long name and both permissions, on a phone', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 640 })
  await server(page, { name: 'Claude'.repeat(10), site: `${'long'.repeat(12)}.example.com`, known: false, sendsTo: null }, ['photos.read', 'photos.organise'])
  await page.goto(`/connect?${QUERY}`)
  await expect(page.getByRole('alert')).toContainText('doesn’t know this app')
  await expect(page.getByRole('checkbox', { name: 'Look.' })).toBeChecked()
  await expect(page.getByRole('checkbox', { name: 'Organise.' })).not.toBeChecked()
  expect(await fits(page)).toBe(true)
  await expectNoSeriousViolations(page)
})

test('a refused app', async ({ page }) => {
  await server(page)
  await page.goto('/connect?error=invalid_client&error_description=anything')
  await expect(page.getByRole('heading', { level: 1, name: 'This app can’t be connected' })).toBeVisible()
  await expect(page.getByText('anything')).toHaveCount(0)
  await expectNoSeriousViolations(page)
})

test('the section on the Account page', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await server(page)
  await page.goto('/account')
  const section = page.getByRole('region', { name: 'Connected apps' })
  await expect(section.getByRole('button', { name: 'Disconnect Claude' })).toBeVisible()
  await section.getByText('How to connect Claude').click()
  await expect(section.getByLabel('Address of this server for Claude')).toHaveValue('https://photos.example.test/mcp')
  expect(await fits(page)).toBe(true)
  await expectNoSeriousViolations(page)
})
