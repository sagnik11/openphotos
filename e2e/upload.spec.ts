import { createHash } from 'node:crypto'
import { mkdirSync, writeFileSync } from 'node:fs'
import { dirname } from 'node:path'
import { expect, test, type Page, type Route } from '@playwright/test'
import { expectNoSeriousViolations } from './a11y'
import { idOf, loaded, makeRow, mockLibrary } from './libraryMock'

// The upload UI against a mocked server (no real server in e2e). The mock follows the contract in
// server/README.md ("Uploads"): 1-based parts, camelCase bodies, error bodies {detail: {code, message}}.

const PART = 256 * 1024

type Session = { id: string; fileName: string; size: number; received: Set<number> }

type Mock = {
  sessions: Map<string, Session>
  puts: Array<{ id: string; part: number }>
  creates: string[]
  /** Called for each part before it is stored: return a status to fail it, or 'hold' to never answer. */
  onPart: (s: Session, part: number) => { status: number; code: string; message?: string; extra?: object } | 'hold' | undefined
  partDelayMs: number
  /** Part requests being answered now, and the most there were (a test may set it back). */
  inFlight: number
  most: number
}

const json = (route: Route, status: number, body: unknown, headers: Record<string, string> = {}) =>
  route.fulfill({ status, contentType: 'application/json', headers, body: JSON.stringify(body) }).catch(() => {})

function describeSession(s: Session) {
  const partCount = Math.ceil(s.size / PART)
  const receivedParts = [...s.received].sort((a, b) => a - b)
  return {
    id: s.id,
    state: 'uploading',
    fileName: s.fileName,
    size: s.size,
    mime: 'image/jpeg',
    kind: 'photo',
    isRaw: false,
    partSize: PART,
    partCount,
    receivedParts,
    receivedBytes: receivedParts.reduce((n, p) => n + Math.min(PART, s.size - (p - 1) * PART), 0),
    createdAt: new Date().toISOString(),
    expiresAt: new Date(Date.now() + 7 * 86_400_000).toISOString(),
    assetId: null,
    duplicate: false,
    failure: null,
  }
}

async function mockServer(page: Page): Promise<Mock> {
  const mock: Mock = { sessions: new Map(), puts: [], creates: [], onPart: () => undefined, partDelayMs: 0, inFlight: 0, most: 0 }
  let next = 1
  await page.route('**/api/**', async (route) => {
    const request = route.request()
    const { pathname } = new URL(request.url())
    const method = request.method()
    if (pathname === '/api/health') return json(route, 200, { status: 'ok', version: 'test' })
    // A signed-in member of a ready server (sign-in is covered by auth.spec.ts).
    if (pathname === '/api/auth/setup/status') return json(route, 200, { needsSetup: false, setupTokenRequired: true })
    if (pathname === '/api/auth/get-session') {
      return json(route, 200, {
        session: { id: 's1', token: 't', userId: 'u1', createdAt: new Date().toISOString() },
        user: { id: 'u1', email: 'm@example.com', name: 'Max', role: 'member' },
      })
    }
    if (pathname === '/api/me') {
      return json(route, 200, { id: 'u1', email: 'm@example.com', displayName: 'Max', role: 'member', libraryId: 'l1', createdAt: '2026-01-01T00:00:00Z' })
    }
    // An empty server library (OP-030; e2e/library.spec.ts covers a full one).
    if (pathname === '/api/library') return json(route, 200, { assets: 0, favorites: 0, albums: 0, syncToken: '0' })
    if (pathname === '/api/assets') return json(route, 200, { items: [], nextCursor: null, syncToken: '0' })
    if (pathname === '/api/albums') return json(route, 200, [])
    if (pathname === '/api/changes') return json(route, 200, { assets: [], removedAssets: [], albums: [], removedAlbums: [], next: '0', more: false })
    if (pathname === '/api/uploads/check') return json(route, 200, { known: {} })
    if (pathname === '/api/uploads' && method === 'GET') {
      return json(route, 200, [...mock.sessions.values()].map(describeSession))
    }
    if (pathname === '/api/uploads' && method === 'POST') {
      expect(request.headers()['x-openphotos-csrf']).toBe('1')
      const body = request.postDataJSON() as { fileName: string; size: number; sha256?: string }
      expect(body.sha256).toMatch(/^[0-9a-f]{64}$/)
      const s: Session = { id: `up-${next++}`, fileName: body.fileName, size: body.size, received: new Set() }
      mock.sessions.set(s.id, s)
      mock.creates.push(s.id)
      return json(route, 201, { duplicate: false, assetId: null, upload: describeSession(s) })
    }
    const part = /^\/api\/uploads\/([^/]+)\/parts\/(\d+)$/.exec(pathname)
    if (part && method === 'PUT') {
      const s = mock.sessions.get(part[1])
      const n = Number(part[2])
      if (!s) return json(route, 404, { detail: { code: 'upload_not_found', message: 'No such upload' } })
      expect(request.headers()['x-openphotos-csrf']).toBe('1')
      mock.puts.push({ id: s.id, part: n })
      const verdict = mock.onPart(s, n)
      if (verdict === 'hold') return new Promise<void>(() => {})
      if (verdict) {
        return json(route, verdict.status, { detail: { code: verdict.code, message: verdict.message ?? verdict.code, ...verdict.extra } })
      }
      mock.most = Math.max(mock.most, ++mock.inFlight)
      if (mock.partDelayMs) await new Promise((r) => setTimeout(r, mock.partDelayMs))
      mock.inFlight--
      s.received.add(n)
      const size = Math.min(PART, s.size - (n - 1) * PART)
      return json(route, 200, { partNumber: n, size, sha256: 'x', alreadyStored: false })
    }
    const other = /^\/api\/uploads\/([^/]+)(\/complete)?$/.exec(pathname)
    if (other) {
      const s = mock.sessions.get(other[1])
      if (!s) return json(route, method === 'DELETE' ? 204 : 404, method === 'DELETE' ? null : { detail: { code: 'upload_not_found', message: 'No such upload' } })
      if (method === 'DELETE') {
        mock.sessions.delete(s.id)
        return route.fulfill({ status: 204 })
      }
      if (other[2]) {
        const missing = Array.from({ length: Math.ceil(s.size / PART) }, (_, i) => i + 1).filter((p) => !s.received.has(p))
        if (missing.length) return json(route, 409, { detail: { code: 'parts_missing', message: 'missing', missingParts: missing } })
        mock.sessions.delete(s.id)
        return json(route, 200, { state: 'complete', assetId: `asset-${s.id}`, duplicate: false })
      }
      return json(route, 200, describeSession(s))
    }
    return json(route, 404, { detail: { code: 'not_found', message: 'nope' } })
  })
  return mock
}

const jpeg = (name: string, size: number) => ({ name, mimeType: 'image/jpeg', buffer: Buffer.alloc(size, 7) })

/** Opens the app and waits until it has found the (mock) server: before that the old Add photos button is shown. */
async function openApp(page: Page) {
  await page.goto('/')
  await expect(page.getByRole('button', { name: 'Upload', exact: true })).toBeVisible()
}

test('uploads several files in parallel with progress, then finishes', async ({ page }) => {
  const mock = await mockServer(page)
  mock.partDelayMs = 250
  await openApp(page)

  const upload = page.getByRole('button', { name: 'Upload', exact: true })
  await expect(upload).toBeVisible()
  await expect(upload).toHaveAttribute('aria-haspopup', 'menu')
  await upload.click()
  await expect(page.getByRole('menuitem', { name: 'Upload files' })).toBeVisible()
  await page.keyboard.press('Escape')

  await page.locator('input[type=file]').first().setInputFiles([
    jpeg('one.jpg', PART * 3),
    jpeg('two.jpg', PART * 2 + 10),
    jpeg('three.jpg', PART * 3),
    jpeg('four.jpg', PART),
  ])

  const region = page.getByRole('region', { name: /Uploading/ })
  await expect(region).toBeVisible()
  const overall = region.getByRole('progressbar', { name: 'Overall upload progress' })
  await expect(overall).toBeVisible()
  // Mid-upload: some progress, not complete, and the page passes axe.
  await expect(region.getByRole('progressbar', { name: /Upload progress of one.jpg/ })).toBeVisible()
  await expectNoSeriousViolations(page)

  await expect(page.getByRole('region', { name: 'Uploads finished' })).toBeVisible({ timeout: 20_000 })
  const done = page.getByRole('region', { name: 'Uploads finished' })
  await expect(done.getByRole('progressbar', { name: 'Overall upload progress' })).toHaveAttribute('aria-valuenow', '100')
  await expect(done.locator('.upload-status', { hasText: 'Uploaded' })).toHaveCount(4)
  await expect(page.getByTestId('upload-live')).toContainText('Uploads finished: 4 uploaded')
  expect(new Set(mock.puts.map((p) => p.id)).size).toBe(4)
  await expectNoSeriousViolations(page)

  await done.getByRole('button', { name: 'Clear finished' }).click()
  await expect(page.getByRole('region', { name: /Upload/ })).toHaveCount(0)
})

test('sends more files at once while that is faster, and loses none when the server is busy', async ({ page, browserName }) => {
  // Everything is mocked before it reaches a connection, except that other browsers still count to six.
  test.skip(browserName !== 'chromium', 'one browser is enough for the timing')
  test.setTimeout(90_000)
  await page.addInitScript(() => {
    Object.defineProperty(PerformanceResourceTiming.prototype, 'nextHopProtocol', { get: () => 'h2' })
  })
  const mock = await mockServer(page)
  mock.partDelayMs = 700
  await openApp(page)
  await page.locator('input[type=file]').first().setInputFiles(Array.from({ length: 150 }, (_, i) => jpeg(`p${i}.jpg`, 20_000 + i)))

  await expect.poll(() => mock.puts.length).toBeGreaterThan(8)
  expect(mock.most).toBe(4)
  await expect.poll(() => mock.most, { timeout: 30_000 }).toBeGreaterThanOrEqual(6)

  // Now the server is busy for a moment: every file arrives all the same.
  mock.partDelayMs = 100
  let refused = 0
  mock.onPart = () => (mock.inFlight >= 3 && refused < 12 ? (refused++, { status: 429, code: 'too_many_requests' }) : undefined)
  await expect(page.getByRole('region', { name: 'Uploads finished' })).toBeVisible({ timeout: 60_000 })
  await expect(page.getByTestId('upload-live')).toContainText('Uploads finished: 150 uploaded')
  expect(refused).toBeGreaterThan(0)
})

test('an upload refused with 401 ends the session and asks to sign in', async ({ page }) => {
  const mock = await mockServer(page)
  mock.onPart = () => ({ status: 401, code: 'unauthenticated', message: 'Sign in' })
  await openApp(page)
  await page.locator('input[type=file]').first().setInputFiles([jpeg('flaky.jpg', PART * 2)])
  // The session provider hears about the 401 and returns to the sign-in screen, keeping the page to come back to.
  await expect(page.getByRole('heading', { level: 1, name: 'Sign in' })).toBeVisible()
  await expect(page).toHaveURL(/\/sign-in\?next=%2F$/)
  await expectNoSeriousViolations(page)
})

test('shows a failure with its reason and retries it', async ({ page }) => {
  const mock = await mockServer(page)
  let ok = false
  mock.onPart = () => (ok ? undefined : { status: 403, code: 'forbidden', message: 'Not allowed' })
  await openApp(page)
  await page.locator('input[type=file]').first().setInputFiles([jpeg('flaky.jpg', PART * 2)])

  const region = page.getByRole('region', { name: 'Uploads finished with errors' })
  await expect(region).toBeVisible()
  await expect(region.getByText('You are signed out. Sign in, then retry.')).toBeVisible()
  await expect(region.locator('.upload-status')).toHaveText('Failed')
  await expectNoSeriousViolations(page)

  ok = true
  await region.getByRole('button', { name: 'Retry flaky.jpg' }).click()
  await expect(page.getByRole('region', { name: 'Uploads finished' })).toBeVisible()
  await expect(page.locator('.upload-status', { hasText: 'Uploaded' })).toHaveCount(1)
})

test('shows the size limit from a 413 and offers no retry', async ({ page }) => {
  const mock = await mockServer(page)
  mock.onPart = () => ({ status: 413, code: 'file_too_large', message: 'too big', extra: { maxBytes: 5_000_000 } })
  await openApp(page)
  await page.locator('input[type=file]').first().setInputFiles([jpeg('huge.jpg', PART)])
  await expect(page.getByText('This file is larger than the server accepts (limit 5 MB).')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Retry huge.jpg' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Remove huge.jpg from the list' })).toBeVisible()
})

test('pauses and resumes a file', async ({ page }) => {
  const mock = await mockServer(page)
  mock.partDelayMs = 400
  await openApp(page)
  await page.locator('input[type=file]').first().setInputFiles([jpeg('slow.jpg', PART * 6)])
  const pause = page.getByRole('button', { name: 'Pause slow.jpg' })
  await pause.click()
  await expect(page.locator('.upload-status', { hasText: 'Paused' })).toBeVisible()
  mock.partDelayMs = 0
  await page.getByRole('button', { name: 'Resume slow.jpg' }).click()
  await expect(page.getByRole('region', { name: 'Uploads finished' })).toBeVisible({ timeout: 20_000 })
})

test('skips unsupported files and says so', async ({ page }) => {
  await mockServer(page)
  await openApp(page)
  await page.locator('input[type=file]').first().setInputFiles([
    jpeg('ok.jpg', PART),
    { name: 'notes.txt', mimeType: 'text/plain', buffer: Buffer.from('hello') },
  ])
  await expect(page.getByText('notes.txt: TXT files are not supported')).toBeVisible()
  await expect(page.getByTestId('upload-live')).toContainText('1 file added, 1 skipped')
})

test('a file dropped anywhere on the window is uploaded, with an overlay while dragging', async ({ page }) => {
  await mockServer(page)
  await openApp(page)

  const dt = await page.evaluateHandle(() => {
    const data = new DataTransfer()
    data.items.add(new File([new Uint8Array(1000)], 'dropped.jpg', { type: 'image/jpeg' }))
    return data
  })
  await page.dispatchEvent('body', 'dragenter', { dataTransfer: dt })
  const overlay = page.getByRole('status').filter({ hasText: 'Drop to upload' })
  await expect(overlay).toBeVisible()
  await expectNoSeriousViolations(page)
  await page.dispatchEvent('body', 'dragover', { dataTransfer: dt })
  await page.dispatchEvent('body', 'drop', { dataTransfer: dt })
  await expect(overlay).toHaveCount(0)
  await expect(page.getByRole('region', { name: 'Uploads finished' })).toBeVisible()
})

test('after a reload, re-selecting the file resumes and sends only the missing parts', async ({ page }, info) => {
  page.on('dialog', (d) => void d.accept()) // the "keep this tab open" warning while uploading
  const mock = await mockServer(page)
  // Parts 1 and 2 are stored; from part 3 on the server never answers (the connection is lost).
  mock.onPart = (_s, part) => (part >= 3 ? 'hold' : undefined)

  const path = info.outputPath('resume.jpg')
  mkdirSync(dirname(path), { recursive: true })
  writeFileSync(path, Buffer.alloc(PART * 4, 9))

  await openApp(page)
  await page.locator('input[type=file]').first().setInputFiles(path)
  await expect.poll(() => mock.sessions.get('up-1')?.received.size).toBe(2)
  await expect.poll(() => mock.puts.some((p) => p.part >= 3)).toBe(true)

  mock.puts.length = 0
  mock.onPart = () => undefined
  await page.reload()

  const region = page.getByRole('region', { name: '1 upload interrupted' })
  await expect(region).toBeVisible()
  await expect(region.getByText(/Select the same files again to resume/)).toBeVisible()
  await expectNoSeriousViolations(page)

  await page.locator('input[type=file]').first().setInputFiles(path)
  await expect(page.getByRole('region', { name: 'Uploads finished' })).toBeVisible({ timeout: 20_000 })
  expect(mock.creates).toEqual(['up-1']) // no second session
  expect(mock.puts.map((p) => p.part).sort()).toEqual([3, 4]) // only the missing parts
})

test('says which photo a file is the same as, and opens it', async ({ page }) => {
  // 150 photos, the first of them far below what the page has loaded.
  const m = await mockLibrary(page, Array.from({ length: 150 }, (_, i) => makeRow(i + 1)))
  const sea = { name: 'DSC_7001.jpg', mimeType: 'image/jpeg', buffer: Buffer.from('the sea') }
  const known = { [createHash('sha256').update(sea.buffer).digest('hex')]: idOf(1) }
  await page.route('**/api/uploads/check', (route) => json(route, 200, { known }))
  await page.goto('/')
  await expect.poll(() => loaded(page)).toBeGreaterThan(5)
  const before = m.rowRequests.length
  await page.locator('input[type=file]').first().setInputFiles([
    { ...sea, name: 'IMG_0001.jpg' },
    sea,
    { ...sea, name: 'sea again.jpg' },
    { name: 'notes.txt', mimeType: 'text/plain', buffer: Buffer.from('hello') },
  ])

  const panel = page.getByRole('region', { name: 'Uploads finished' })
  await expect(panel).toBeVisible()
  await expect(panel.getByText('4 files: 1 already in your library, 2 exact copies of other photos, 1 skipped')).toBeVisible()
  await expect(panel.getByRole('link', { name: 'Already in your library: open IMG_0001.jpg' })).toBeVisible()
  const same = panel.getByRole('link', { name: 'Same as IMG_0001.jpg' })
  await expect(same).toHaveCount(2)
  await expect(same.first().locator('img')).toHaveJSProperty('complete', true)
  expect(m.rowRequests.slice(before).filter((ids) => ids.includes(idOf(1)))).toHaveLength(1)
  await expectNoSeriousViolations(page)

  await same.first().focus()
  await page.keyboard.press('Enter')
  await expect(page).toHaveURL(new RegExp(`[?]open=${idOf(1)}$`))
  const viewer = page.getByRole('dialog', { name: /IMG_0001/ })
  await expect(viewer).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(viewer).toHaveCount(0)
  await expect(page).not.toHaveURL(/open=/)
  await expect(panel).toBeVisible()
})
