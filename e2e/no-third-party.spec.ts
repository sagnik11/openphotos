import { fileURLToPath } from 'node:url'
import { expect, test } from '@playwright/test'

const fixture = (name: string) => fileURLToPath(new URL(`./fixtures/${name}`, import.meta.url))

test('makes no requests to other origins and violates no CSP', async ({ page, baseURL }) => {
  const appOrigin = new URL(baseURL!).origin
  const requestedUrls: string[] = []
  page.on('request', (request) => requestedUrls.push(request.url()))

  // Record CSP violations from the first script onward, in every browser engine.
  await page.addInitScript(() => {
    ;(window as unknown as { cspViolations: string[] }).cspViolations = []
    document.addEventListener('securitypolicyviolation', (event) => {
      ;(window as unknown as { cspViolations: string[] }).cspViolations.push(
        `${event.violatedDirective} ${event.blockedURI}`,
      )
    })
  })
  const consoleCspMessages: string[] = []
  page.on('console', (message) => {
    if (/Content Security Policy/i.test(message.text())) consoleCspMessages.push(message.text())
  })

  const response = await page.goto('/')
  expect(response?.headers()['content-security-policy']).toContain("default-src 'self'")
  await page.locator('input[type=file]').setInputFiles([fixture('sunset.png')])
  await page.getByRole('button', { name: 'Open sunset' }).click()
  const viewer = page.getByRole('dialog', { name: 'sunset' })
  await expect(viewer).toBeVisible()
  await viewer.getByRole('button', { name: 'Close photo' }).click()
  await expect(viewer).toHaveCount(0)

  const thirdParty = requestedUrls.filter((url) => {
    const { protocol, origin } = new URL(url)
    return !(origin === appOrigin || protocol === 'data:' || protocol === 'blob:')
  })
  expect(thirdParty, `requests to other origins:\n${thirdParty.join('\n')}`).toEqual([])

  const fontRequests = requestedUrls.filter((url) => /\.woff2?($|\?)/.test(url))
  expect(fontRequests.length, 'Manrope should load from the app origin').toBeGreaterThan(0)

  const violations = await page.evaluate(
    () => (window as unknown as { cspViolations: string[] }).cspViolations,
  )
  expect(violations, 'securitypolicyviolation events').toEqual([])
  expect(consoleCspMessages, 'console CSP messages').toEqual([])
})
