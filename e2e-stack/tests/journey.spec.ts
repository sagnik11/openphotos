import { randomBytes } from 'node:crypto'
import { mkdtempSync, readFileSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { expect, test, request as apiRequest, type Browser, type BrowserContext, type Page } from '@playwright/test'
import { loadState } from '../lib/stack'
import { makeCameraFiles, makeMedia, renderJpeg, sha256, type Media } from '../lib/media'
import { App, fetchOver } from '../lib/mcp'
import { readZip } from '../lib/zip'

// One story on the real production stack, in order: the owner sets the server up, uploads, views and downloads
// photos, invites a member, and signs out and in again. Every step needs the one before it (serial mode).
// What must not happen is checked in every step: no request may leave the stack's own origin.

test.describe.configure({ mode: 'serial' })

const state = loadState()
const ORIGIN = new URL(state.baseURL).origin
const SESSION_COOKIE = '__Host-openphotos.session_token'
const unique = () => randomBytes(18).toString('base64url')

const owner = { email: 'owner@example.com', name: 'Olivia Owner', password: `owner-${unique()}` }
const member = { email: 'member@example.com', name: 'Max Member', password: `member-${unique()}` }

type Session = { context: BrowserContext; page: Page }

let media: Media
let ownerSession: Session
let memberSession: Session
/** Requests to any origin other than the stack's own. */
const foreignRequests: string[] = []
/** Asset ids of the owner's library, by display name, filled in by the upload step. */
const assetIds = new Map<string, string>()

async function open(browser: Browser): Promise<Session> {
  const context = await browser.newContext({
    baseURL: state.baseURL,
    ignoreHTTPSErrors: true,
    acceptDownloads: true,
    viewport: { width: 1280, height: 900 },
  })
  await context.tracing.start({ screenshots: true, snapshots: true })
  context.on('request', (request) => {
    const url = new URL(request.url())
    if (['data:', 'blob:', 'about:'].includes(url.protocol)) return
    if (url.origin !== ORIGIN) foreignRequests.push(`${request.method()} ${request.url()}`)
  })
  return { context, page: await context.newPage() }
}

test.beforeAll(async ({ browser }) => {
  media = await makeMedia(browser, mkdtempSync(join(tmpdir(), 'openphotos-e2e-media-')), state.clip, join(import.meta.dirname, '../../e2e/fixtures/forest.png'))
  ownerSession = await open(browser)
  memberSession = await open(browser)
})

// Playwright needs the destructuring pattern, even an empty one.
// oxlint-disable-next-line no-empty-pattern
test.afterEach(async ({}, testInfo) => {
  if (testInfo.status !== testInfo.expectedStatus) {
    for (const [name, session] of [['owner', ownerSession], ['member', memberSession]] as const) {
      if (!session.page.isClosed()) {
        await testInfo.attach(`${name}-page`, { body: await session.page.screenshot().catch(() => Buffer.alloc(0)), contentType: 'image/png' })
        await testInfo.attach(`${name}-url`, { body: session.page.url(), contentType: 'text/plain' })
      }
    }
  }
  expect.soft(foreignRequests, 'no request may leave the stack').toEqual([])
})

test.afterAll(async () => {
  for (const [name, session] of [['owner', ownerSession], ['member', memberSession]] as const) {
    await session?.context.tracing.stop({ path: join(import.meta.dirname, '..', 'test-results', `trace-${name}.zip`) }).catch(() => {})
    await session?.context.close().catch(() => {})
  }
})

// --- helpers --------------------------------------------------------------------------------------

type AssetRow = {
  id: string
  fileName: string
  kind: 'photo' | 'video'
  isRaw: boolean
  pair: { id: string; fileName: string; isRaw: boolean } | null
  takenAt: { local: string | null }
  previewStatus: string
  previewError: string | null
  videoStatus: string | null
  durationMs: number | null
  width: number | null
}

async function listAssets(page: Page): Promise<AssetRow[]> {
  const response = await page.request.get('/api/assets?limit=200')
  expect(response.status(), await response.text()).toBe(200)
  return ((await response.json()) as { items: AssetRow[] }).items
}

/** Polls until `ready` holds, reloading the page now and then so the grid shows what the server knows. */
async function waitFor(page: Page, what: string, ready: () => Promise<boolean>, timeout: number) {
  await expect
    .poll(
      async () => {
        if (await ready()) return true
        await page.reload()
        return false
      },
      { message: what, timeout, intervals: [4_000] },
    )
    .toBe(true)
}

/** A tile's open button: its name, then the badges it shows ("Open DSC_0100, RAW"). */
const tile = (page: Page, name: string) => page.getByRole('button', { name: new RegExp(`^Open ${name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}(,|$)`) })

async function openViewer(page: Page, name: string) {
  await tile(page, name).click()
  const dialog = page.getByRole('dialog', { name })
  await expect(dialog).toBeVisible()
  return dialog
}

async function closeViewer(page: Page) {
  await page.keyboard.press('Escape')
  await expect(page.getByRole('dialog')).toHaveCount(0)
}

/** Clicks a download link of the viewer and returns the SHA-256 of what the browser saved. */
async function downloaded(page: Page, link: string, expectedName: string): Promise<string> {
  const dialog = page.getByRole('dialog')
  const [download] = await Promise.all([page.waitForEvent('download'), dialog.getByRole('link', { name: link, exact: true }).click()])
  expect(download.suggestedFilename()).toBe(expectedName)
  const path = await download.path()
  expect(path, 'the download was saved').toBeTruthy()
  return sha256(path)
}

async function expectSessionCookie(context: BrowserContext, page: Page) {
  const cookie = (await context.cookies()).find((c) => c.name === SESSION_COOKIE)
  expect(cookie, `the ${SESSION_COOKIE} cookie`).toBeTruthy()
  expect(cookie!.secure, 'Secure').toBe(true)
  expect(cookie!.httpOnly, 'HttpOnly').toBe(true)
  expect(['Lax', 'Strict'], 'SameSite').toContain(cookie!.sameSite)
  expect(cookie!.path).toBe('/')
  // A __Host- cookie has no Domain attribute (it is bound to the exact host).
  expect(cookie!.domain.startsWith('.')).toBe(false)
  expect(await page.evaluate(() => document.cookie), 'script cannot read the session').not.toContain('session_token')
}

async function signIn(page: Page, who: { email: string; password: string }) {
  await page.goto('/sign-in')
  await page.locator('#signin-email').fill(who.email)
  await page.locator('#signin-password').fill(who.password)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Upload', exact: true })).toBeVisible()
}

async function signOut(page: Page) {
  await page.goto('/account')
  await page.locator('.section-heading').getByRole('button', { name: 'Sign out', exact: true }).click()
  await expect(page).toHaveURL(/\/sign-in/)
}

// --- 1. first run ---------------------------------------------------------------------------------

test('first run: owner account, recovery kit, bucket, library', async () => {
  const { page } = ownerSession

  await page.goto('/')
  await expect(page).toHaveURL(/\/setup\/token$/)
  await page.locator('#setup-token').fill(state.setupToken)
  await page.getByRole('button', { name: 'Continue' }).click()

  await expect(page).toHaveURL(/\/setup\/account$/)
  await page.locator('#owner-name').fill(owner.name)
  await page.locator('#owner-email').fill(owner.email)
  await page.locator('#owner-password').fill(owner.password)
  await page.locator('#owner-confirm').fill(owner.password)
  await page.getByRole('button', { name: 'Create owner account' }).click()

  // The recovery kit is shown once; two of its groups are typed back to prove it was saved.
  await expect(page).toHaveURL(/\/setup\/kit$/)
  await page.getByRole('button', { name: 'Create my recovery kit' }).click()
  await expect(page.locator('.kit-groups code').first()).toBeVisible()
  const groups = await page.locator('.kit-groups code').allTextContents()
  expect(groups).toHaveLength(12)
  // A person takes a while to write the kit down. Wait longer than the worker's 5 s key poll, so the worker
  // always sees the keys while they are set up but not confirmed (kit_unconfirmed). A worker that started
  // processing then, and never looked again, left every upload "preview pending" (run 50853228459); this
  // makes that race happen on every run instead of now and then.
  await page.waitForTimeout(7_000)
  await page.getByLabel('I have saved my recovery kit in a safe place.').check()
  await page.getByRole('button', { name: 'Continue' }).click()

  await expect(page).toHaveURL(/\/setup\/confirm$/)
  for (const field of ['kit-group-1', 'kit-group-2']) {
    const n = Number(/(\d+)/.exec((await page.locator(`label[for="${field}"]`).textContent()) ?? '')?.[1])
    expect(n).toBeGreaterThan(0)
    await page.locator(`#${field}`).fill(groups[n - 1]!)
  }
  await page.getByRole('button', { name: 'Confirm kit' }).click()

  // The bucket: SeaweedFS inside the compose network, path-style addressing.
  await expect(page).toHaveURL(/\/setup\/storage$/)
  await page.locator('#bucket-kind').selectOption('s3-compatible')
  await page.locator('#bucket-name').fill(state.bucket)
  await page.locator('#bucket-endpoint').fill('http://seaweedfs:8333')
  await page.locator('#bucket-region').fill('us-east-1')
  await page.getByLabel(/path-style/).check()
  await page.locator('#bucket-key').fill(state.s3Key)
  await page.locator('#bucket-secret').fill(state.s3Secret)
  await page.getByRole('button', { name: 'Test connection' }).click()
  const save = page.getByRole('button', { name: 'Save bucket' })
  await expect(save).toBeEnabled({ timeout: 60_000 })
  await save.click()

  await expect(page).toHaveURL(/\/setup\/done$/)
  await page.getByRole('link', { name: 'Open my library' }).click()
  await expect(page).toHaveURL(`${ORIGIN}/`)
  await expect(page.getByRole('button', { name: 'Upload', exact: true })).toBeVisible()
  await expectSessionCookie(ownerSession.context, page)
})

// --- 2. upload ------------------------------------------------------------------------------------

test('upload: photos, a RAW+JPEG pair, a video and a 60 MB file at once, then processing finishes', async () => {
  test.setTimeout(12 * 60_000)
  const { page } = ownerSession
  await page.goto('/')

  // No HEIC: the repository has none, and an encoder is not worth a dependency here (see README.md).
  expect(media.all.map((f) => f.name).sort()).toEqual(['DSC_0100.JPG', 'DSC_0100.NEF', 'big-scan.jpg', 'clip.mp4', 'forest.png', 'sunset-exif.jpg'])
  expect(media.large.bytes).toBeGreaterThanOrEqual(60 * 1024 * 1024)
  await page.locator('input[type=file]').first().setInputFiles(media.all.map((f) => f.path))

  await expect(page.getByText(/^Uploads finished/).first()).toBeVisible({ timeout: 8 * 60_000 })
  await expect(page.getByText('Uploads finished with errors')).toHaveCount(0)
  const files = await page.locator('.upload-row').evaluateAll((rows) => rows.map((r) => `${r.textContent}`))
  await test.info().attach('upload-rows', { body: files.join('\n'), contentType: 'text/plain' })

  // Processing: the worker makes thumbnails and previews, reads the metadata, pairs the RAW with its JPEG
  // (the RAW then disappears from the grid) and prepares the video.
  const pairStem = media.rawPair.stem
  const wanted = ['sunset-exif', pairStem, 'clip', 'big-scan', 'forest']
  let rows: AssetRow[] = []
  const settled = waitFor(
    page,
    'every file is processed',
    async () => {
      rows = await listAssets(page)
      for (const row of rows) {
        expect(row.previewStatus, `${row.fileName}: ${row.previewError}`).not.toBe('failed')
        expect(row.videoStatus, `${row.fileName} video`).not.toBe('failed')
      }
      const done = rows.every((r) => r.previewStatus === 'ready' && (r.kind !== 'video' || r.videoStatus === 'ready'))
      const paired = rows.find((r) => r.fileName === media.rawPair.jpeg.name)?.pair?.isRaw === true
      return rows.length === wanted.length && done && paired
    },
    4 * 60_000,
  )
  await settled.catch((error: unknown) => {
    const summary = rows.map((r) => `${r.fileName}: preview ${r.previewStatus}/${r.previewError}, video ${r.videoStatus}, pair ${r.pair?.fileName ?? '-'}, taken ${r.takenAt.local}`)
    throw new Error(`${String(error)}\nassets (${rows.length}):\n${summary.join('\n')}`, { cause: error })
  })
  for (const row of rows) assetIds.set(row.fileName.replace(/\.[^.]+$/, ''), row.id)
  expect([...assetIds.keys()].sort()).toEqual([...wanted].sort())

  // The EXIF capture date, not the upload time, orders and dates the photo.
  const exif = rows.find((r) => r.fileName === media.exifJpeg.name)!
  expect(exif.takenAt.local).toMatch(/^2023-07-15T10:20:30/)
  expect(rows.find((r) => r.fileName === 'clip.mp4')!.durationMs).toBeGreaterThan(1000)

  // The grid: every tile has its thumbnail, the pair is one tile marked RAW, the video shows its length.
  await page.reload()
  for (const name of wanted) {
    await expect(tile(page, name), name).toHaveCount(1)
    if (name === 'clip') continue
    await expect
      .poll(() => tile(page, name).locator('img').evaluate((img: HTMLImageElement) => img.complete && img.naturalWidth > 0), { message: `thumbnail of ${name}` })
      .toBe(true)
  }
  await expect(page.locator('.photo-tile-state')).toHaveCount(0)
  await expect(tile(page, pairStem).locator('.photo-badge--end')).toHaveText('RAW')
  await expect(tile(page, 'clip').locator('.photo-badge')).toContainText(/\d:\d\d/)
  // The EXIF date: the tile's name says it (on the timeline the date shows in the group header, not under the tile).
  await expect(tile(page, 'sunset-exif').locator('..')).toHaveAttribute('aria-label', /2023/)
  await expect(page.getByRole('rowheader', { name: /2023/ }).first()).toBeVisible()
})

// --- 3. view --------------------------------------------------------------------------------------

test('view: the viewer shows the preview image and plays the video', async () => {
  const { page } = ownerSession
  await page.goto('/')

  for (const name of ['sunset-exif', media.rawPair.stem, 'big-scan', 'forest']) {
    const dialog = await openViewer(page, name)
    const image = dialog.locator('.lightbox-media img')
    await expect.poll(() => image.evaluate((img: HTMLImageElement) => img.complete && img.naturalWidth), { message: `preview of ${name}` }).toBeGreaterThan(0)
    // A derivative made by the worker, not the original.
    expect(await image.evaluate((img: HTMLImageElement) => img.currentSrc)).toContain('/preview')
    await closeViewer(page)
  }

  const dialog = await openViewer(page, 'clip')
  const video = dialog.locator('video')
  await expect(video).toBeVisible()
  expect(await video.getAttribute('src')).toContain(`/api/assets/${assetIds.get('clip')}/video`)
  const h264 = await video.evaluate((v: HTMLVideoElement) => v.canPlayType('video/mp4; codecs="avc1.640028"') !== '')
  if (h264) {
    await video.evaluate((v: HTMLVideoElement) => {
      v.muted = true
      return v.play()
    })
    await expect.poll(() => video.evaluate((v: HTMLVideoElement) => v.videoWidth > 0 && v.currentTime > 0)).toBe(true)
  } else {
    test.info().annotations.push({ type: 'note', description: 'this browser has no H.264: delivery checked, not playback' })
    const ranged = await page.request.get(`/api/assets/${assetIds.get('clip')}/video`, { headers: { Range: 'bytes=0-99' } })
    expect(ranged.status()).toBe(206)
  }
  await closeViewer(page)
})

// --- 4. download ----------------------------------------------------------------------------------

test('download: originals come back byte for byte (the decryption round trip)', async () => {
  test.setTimeout(6 * 60_000)
  const { page } = ownerSession
  await page.goto('/')

  await openViewer(page, 'sunset-exif')
  expect(await downloaded(page, 'Download original', media.exifJpeg.name)).toBe(media.exifJpeg.sha256)
  await closeViewer(page)

  // A RAW+JPEG pair is one item with a download for each file.
  await openViewer(page, media.rawPair.stem)
  expect(await downloaded(page, 'Download RAW', media.rawPair.raw.name)).toBe(media.rawPair.raw.sha256)
  expect(await downloaded(page, 'Download JPEG', media.rawPair.jpeg.name)).toBe(media.rawPair.jpeg.sha256)
  await closeViewer(page)

  await openViewer(page, 'clip')
  expect(await downloaded(page, 'Download original', media.video.name)).toBe(media.video.sha256)
  await closeViewer(page)

  await openViewer(page, 'big-scan')
  expect(await downloaded(page, 'Download original', media.large.name)).toBe(media.large.sha256)
  await closeViewer(page)
})

// --- 5. invite ------------------------------------------------------------------------------------

test('invite: the owner invites a member, who joins, sees an empty library and cannot read the owner’s photos', async () => {
  const { page } = ownerSession
  await page.goto('/admin/users')
  await page.getByRole('button', { name: 'Create invite link' }).click()
  const link = await page.locator('.created-link input').inputValue()
  expect(link).toContain('/invite')
  expect(new URL(link).origin).toBe(ORIGIN)

  const mp = memberSession.page
  await mp.goto(link)
  await mp.locator('#invite-email').fill(member.email)
  await mp.locator('#invite-name').fill(member.name)
  await mp.locator('#invite-password').fill(member.password)
  await mp.locator('#invite-confirm').fill(member.password)
  await mp.locator('#invite-ack').check()
  await mp.getByRole('button', { name: 'Create my account' }).click()
  await expect(mp).toHaveURL(`${ORIGIN}/`)
  await expect(mp.getByRole('button', { name: 'Upload', exact: true })).toBeVisible()
  await expectSessionCookie(memberSession.context, mp)

  // An empty library of their own.
  expect(await listAssets(mp)).toEqual([])
  await expect(mp.getByRole('button', { name: /^Open / })).toHaveCount(0)
  const me = await (await mp.request.get('/api/me')).json()
  expect(me.role).toBe('member')
  expect(me.email).toBe(member.email)

  // The owner's assets answer 404 (not 403: their existence is not revealed), whatever the variant.
  expect(assetIds.size).toBe(5)
  for (const id of assetIds.values()) {
    for (const path of ['', '/thumb', '/thumb_s', '/preview', '/original', '/original?download=1']) {
      const response = await mp.request.get(`/api/assets/${id}${path}`)
      expect(response.status(), `member GET /api/assets/${id}${path}`).toBe(404)
    }
  }
  // And without any session it is a plain refusal.
  const anonymous = await apiRequest.newContext({ baseURL: state.baseURL, ignoreHTTPSErrors: true })
  const [first] = [...assetIds.values()]
  expect([401, 403]).toContain((await anonymous.get(`/api/assets/${first}/thumb`)).status())
  await anonymous.dispose()

  // The owner's own view is unchanged.
  expect((await listAssets(page)).length).toBe(5)
})

// --- 5b. album sharing through the API (the UI flow is step 8) -----------------------------------------------

test('share an album with the member by email (API): it is listed under shared albums and downloads as a ZIP', async () => {
  const writes = { 'X-OpenPhotos-CSRF': '1', Origin: ORIGIN }
  const op = ownerSession.page
  const mp = memberSession.page
  const shared = [media.exifJpeg, media.rawPair.jpeg]
  const ids = [assetIds.get('sunset-exif')!, assetIds.get(media.rawPair.stem)!]

  const created = await op.request.post('/api/albums', { headers: writes, data: { name: 'Holiday', assetIds: ids } })
  expect(created.status(), await created.text()).toBe(201)
  const album = (await created.json()) as { id: string }

  // Before the share the member cannot see it.
  expect((await mp.request.get('/api/shared-albums')).status()).toBe(200)
  expect(((await (await mp.request.get('/api/shared-albums')).json()) as unknown[]).length).toBe(0)
  const link = await mp.request.post('/api/downloads/links', { headers: writes, data: { albumId: album.id } })
  expect(link.status(), 'not shared yet').toBe(404)

  const share = await op.request.post(`/api/albums/${album.id}/shares`, { headers: writes, data: { email: member.email, role: 'viewer' } })
  expect(share.status(), await share.text()).toBe(201)
  const result = (await share.json()) as { status: string; share: { email: string; status: string } }
  expect(result.status).toBe('shared')
  expect(result.share).toMatchObject({ email: member.email, status: 'active' })

  const listed = (await (await mp.request.get('/api/shared-albums')).json()) as Array<{ id: string; name: string }>
  expect(listed.map((a) => a.id)).toEqual([album.id])

  const made = await mp.request.post('/api/downloads/links', { headers: writes, data: { albumId: album.id } })
  expect(made.status(), await made.text()).toBe(201)
  const { url } = (await made.json()) as { url: string }
  const zip = await mp.request.get(url)
  expect(zip.status()).toBe(200)
  const files = readZip(await zip.body())
  for (const file of shared) {
    const entry = [...files].find(([name]) => name.endsWith(file.name))
    expect(entry, `${file.name} is in the archive: ${[...files.keys()].join(', ')}`).toBeTruthy()
    expect(sha256(entry![1]), `${file.name} in the archive`).toBe(file.sha256)
  }

  // Only what the album holds: the rest of the owner's library stays closed to the member.
  expect((await mp.request.get(`/api/assets/${assetIds.get('big-scan')}/original`)).status()).toBe(404)
  expect(await listAssets(mp)).toEqual([])
})

// --- 5c. connected apps ---------------------------------------------------------------------------------------

/** Opens the address an app asks for, says yes on the page of the server (to changing things only with `organise`), and returns where the browser is sent. */
async function sayYes(context: BrowserContext, address: URL, { who, organise = false }: { who?: { email: string; password: string }; organise?: boolean } = {}): Promise<URL> {
  const page = await context.newPage()
  let back: URL | null = null
  await page.route('http://127.0.0.1:41234/**', (route) => {
    back = new URL(route.request().url())
    return route.fulfill({ body: 'Back in the app.' })
  })
  await page.goto(address.href)
  if (who) {
    await expect(page).toHaveURL(/\/sign-in\?next=/)
    await page.locator('#signin-email').fill(who.email)
    await page.locator('#signin-password').fill(who.password)
    await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  }
  await expect(page.getByRole('heading', { name: 'Connect Claude Code to your photos?' })).toBeVisible()
  await expect(page.getByText('sent to Anthropic, the company behind Claude')).toBeVisible()
  await expect(page.getByText('Your answer goes to a program on this computer.')).toBeVisible()
  await expect(page.getByRole('checkbox', { name: /^Look\./ })).toBeChecked()
  await expect(page.getByRole('checkbox', { name: /^Organise\./ })).not.toBeChecked()
  if (organise) await page.getByRole('checkbox', { name: /^Organise\./ }).check()
  await page.getByRole('button', { name: 'Connect', exact: true }).click()
  await expect.poll(() => back?.pathname).toBe('/callback')
  await page.close()
  return back!
}

type Found = { photos: { id: string; file_name: string; link: string }[]; total: number }

for (const [version, mode] of [
  ['2026-07-28', { pin: '2026-07-28' }],
  ['2025-11-25', 'legacy'],
] as const) {
  test(`connected apps: the official MCP client (${version}) signs in, searches, looks, downloads, refreshes and is disconnected`, async ({ browser }) => {
    const { page, context } = ownerSession
    const http = await apiRequest.newContext({ baseURL: state.baseURL, ignoreHTTPSErrors: true })
    // The same person in a browser window of its own: the callback of the app is another origin on purpose.
    const window = await browser.newContext({ ignoreHTTPSErrors: true, storageState: await context.storageState() })
    const app = new App(new URL('/mcp', ORIGIN), mode, fetchOver(http))
    const client = await app.connect((address) => sayYes(window, address))
    expect(client.getNegotiatedProtocolVersion()).toBe(version)

    const { tools } = await client.listTools()
    expect(tools.map((t) => t.name)).toEqual(['search_photos', 'list_albums', 'list_people', 'library_overview', 'get_photo_details', 'view_photos', 'get_download_link', 'view_video', 'get_video_clip'])
    expect(tools.every((t) => t.annotations?.readOnlyHint === true)).toBe(true)

    const found = await app.call<Found>('search_photos', { date_from: '2023-07-15', date_to: '2023-07-15' })
    expect(found.photos.map((p) => p.file_name)).toEqual([media.exifJpeg.name])
    const id = assetIds.get('sunset-exif')!
    expect(found.photos[0]).toMatchObject({ id, link: `${ORIGIN}/?open=${id}` })
    expect((await app.call<{ total: number }>('library_overview')).total).toBe(5)

    const seen = await app.result('view_photos', { ids: [id, assetIds.get('big-scan')!] })
    expect(JSON.stringify(seen).length).toBeLessThan(140_000)
    const pictures = seen.content.filter((c) => c.type === 'image')
    expect(pictures).toHaveLength(2)
    for (const picture of pictures) expect(Buffer.from(picture.data, 'base64').subarray(8, 12).toString()).toBe('WEBP')

    // Without a session, but the very file; and it is never written down or shown to other pages.
    const link = await app.call<{ url: string }>('get_download_link', { id })
    const file = await http.get(link.url)
    expect(file.status()).toBe(200)
    expect(sha256(await file.body())).toBe(media.exifJpeg.sha256)
    expect(file.headers()).toMatchObject({ 'cache-control': 'private, no-store, no-transform', 'referrer-policy': 'no-referrer' })
    expect(file.headers()['content-disposition']).toMatch(/^attachment;/)

    // A video: moments of all of it, then closer, then a clip that the app gets as a link and never as data.
    const film = assetIds.get('clip')!
    for (const part of [{}, { start: 0.2, end: 0.8, frames: 4 }]) {
      const look = await app.result('view_video', { id: film, ...part })
      expect(look.isError, JSON.stringify(look.content).slice(0, 500)).toBeFalsy()
      expect(JSON.stringify(look).length).toBeLessThan(140_000)
      expect(look.content.map((c) => c.type)).toEqual(['text', 'image'])
      const { video } = look.structuredContent as { video: { frame_times: number[]; length_seconds: number } }
      expect(video.frame_times.length).toBeGreaterThan(2)
      expect(Math.max(...video.frame_times)).toBeLessThanOrEqual('end' in part ? 0.9 : video.length_seconds)
    }
    const clips = []
    for (const quality of ['preview', 'original']) {
      const clip = await app.call<{ url: string; bytes: number }>('get_video_clip', { id: film, start: 0.2, end: 1, quality })
      expect(clip).toMatchObject({ type: 'video/mp4', quality })
      const cut = await http.get(clip.url)
      expect(cut.status()).toBe(200)
      const bytes = await cut.body()
      expect([bytes.length, bytes.subarray(4, 8).toString()]).toEqual([clip.bytes, 'ftyp'])
      expect(cut.headers()).toMatchObject({ 'content-type': 'video/mp4', 'cache-control': 'private, no-store, no-transform', 'referrer-policy': 'no-referrer' })
      expect(cut.headers()['content-disposition']).toMatch(/^attachment;/)
      clips.push(clip)
    }
    // Times and quality are not in the address: whatever is changed in it, there is nothing behind it.
    expect((await http.get(clips[0]!.url.replace(/.$/, (last) => (last === '0' ? '1' : '0')))).status()).toBe(404)
    expect((await app.result('get_video_clip', { id: film, start: 0, end: 61 })).isError).toBe(true)

    // Organise was not ticked: refused. The client asks the person once more, who ticks it this time.
    const make = { name: 'Made by Claude', photo_ids: [id] }
    await expect(app.call('create_album', make)).rejects.toThrow(/.+/)
    expect(app.asked!.searchParams.get('scope')!.split(' ').sort()).toEqual(['offline_access', 'photos.organise', 'photos.read'])
    const more = await app.askAgain((address) => sayYes(window, address, { organise: true }))
    const changing = (await more.listTools()).tools.filter((t) => !t.annotations?.readOnlyHint)
    expect(changing.map((t) => [t.name, t.annotations?.destructiveHint])).toEqual([
      ['create_album', false],
      ['add_to_album', false],
      ['remove_from_album', true],
      ['set_favorite', false],
      ['add_tags', false],
      ['remove_tags', true],
    ])
    const { created } = await app.call<{ created: { id: string; link: string } }>('create_album', make)
    expect(created).toMatchObject({ name: make.name, photos: 1, link: `${ORIGIN}/albums/${created.id}` })
    expect(await app.call('add_tags', { photo_ids: [id], tags: ['by claude'] })).toMatchObject({ new_tags: ['by claude'], changed: [id] })
    // An album that somebody else sees: only when the person knows that.
    const { albums } = await app.call<{ albums: { id: string }[] }>('list_albums', { name: 'Holiday' })
    const warned = await app.result('add_to_album', { album_id: albums[0]!.id, photo_ids: [film] })
    expect(warned.isError).toBe(true)
    expect(JSON.stringify(warned.content)).toContain('shared with 1 person')
    // The person sees what was made, and can take it back.
    await page.goto(created.link)
    await expect(page.getByRole('heading', { level: 1, name: make.name })).toBeVisible()
    await expect(page.getByRole('button', { name: /^Open / })).toHaveCount(1)
    const writes = { 'X-OpenPhotos-CSRF': '1', Origin: ORIGIN }
    const { items } = (await (await page.request.get(`/api/assets/${id}/tags`)).json()) as { items: { id: string; name: string }[] }
    expect(items.map((t) => t.name)).toEqual(['by claude'])
    expect((await page.request.delete(`/api/tags/${items[0]!.id}`, { headers: writes })).status()).toBe(204)
    expect((await page.request.delete(`/api/albums/${created.id}`, { headers: writes })).status()).toBe(204)

    // The token opens /mcp and nothing else, and the session does not open /mcp.
    const headers = { Authorization: `Bearer ${app.current!.access_token}` }
    for (const path of ['/api/me', '/api/assets', `/api/assets/${id}/original`]) expect((await http.get(path, { headers })).status(), path).toBe(401)
    expect((await page.request.post('/mcp', { headers: { 'X-OpenPhotos-CSRF': '1' }, data: {} })).status()).toBe(401)
    expect((await http.post('/mcp', { headers: { ...headers, Origin: 'https://evil.example' }, data: {} })).status()).toBe(403)

    // A token that no longer works is exchanged for a new one, without the person.
    const before = app.current!
    app.current = { ...before, access_token: 'over' }
    expect((await app.call<Found>('search_photos')).total).toBe(5)
    expect(app.current.access_token).not.toBe(before.access_token)
    expect(app.current.refresh_token).not.toBe(before.refresh_token)
    expect(app.asked).toBeNull()

    await page.goto('/account')
    const section = page.getByRole('region', { name: 'Connected apps' })
    await section.getByRole('button', { name: 'Disconnect Claude Code' }).click()
    await expect(section.getByText('Claude Code is disconnected.')).toBeAttached()
    await expect(app.call('search_photos')).rejects.toThrow(/.+/)
    expect(app.current, 'its refresh token is worth nothing either').toBeUndefined()
    expect(app.asked, 'it would have to ask the person again').not.toBeNull()
    for (const { url } of [link, ...clips]) expect((await http.get(url)).status()).toBe(404)
    await window.close()
    await http.dispose()
  })
}

test('connected apps: the member signs in on the way, and the app sees only what the member sees', async ({ browser }) => {
  const http = await apiRequest.newContext({ baseURL: state.baseURL, ignoreHTTPSErrors: true })
  const window = await browser.newContext({ ignoreHTTPSErrors: true })
  const app = new App(new URL('/mcp', ORIGIN), 'auto', fetchOver(http))
  await app.connect((address) => sayYes(window, address, { who: member }))

  expect((await app.call<Found>('search_photos')).total).toBe(0)
  const shared = await app.call<Found>('search_photos', { albums: ['Holiday'] })
  expect(shared.photos.map((p) => p.id).sort()).toEqual([assetIds.get('sunset-exif')!, assetIds.get(media.rawPair.stem)!].sort())
  for (const [tool, args] of [
    ['get_photo_details', { id: assetIds.get('big-scan') }],
    ['get_download_link', { id: assetIds.get('big-scan') }],
    ['view_photos', { ids: [assetIds.get('big-scan')] }],
    ['view_video', { id: assetIds.get('clip') }],
    ['get_video_clip', { id: assetIds.get('clip'), start: 0, end: 1 }],
  ] as const) {
    expect((await app.result(tool, args)).isError, tool).toBe(true)
  }
  await window.close()
  await http.dispose()
})

// --- 6. sign out and in again -----------------------------------------------------------------------

test('sign out and sign in again, with the right session cookie flags', async () => {
  for (const [session, who] of [[ownerSession, owner], [memberSession, member]] as const) {
    const { page, context } = session
    await signOut(page)
    expect((await context.cookies()).find((c) => c.name === SESSION_COOKIE)?.value ?? '').toBe('')
    expect((await page.request.get('/api/me')).status()).toBe(401)
    // The library is not reachable signed out.
    await page.goto('/')
    await expect(page).toHaveURL(/\/sign-in/)

    await signIn(page, who)
    await expectSessionCookie(context, page)
    expect((await page.request.get('/api/me')).status()).toBe(200)
  }
  // The owner still sees everything, the member still nothing.
  await ownerSession.page.goto('/')
  await expect(ownerSession.page.getByRole('button', { name: /^Open / })).toHaveCount(5)
  await memberSession.page.goto('/')
  await expect(memberSession.page.getByRole('button', { name: /^Open / })).toHaveCount(0)
})

// --- 8. album sharing through the UI ----------------------------------------------------------------------

test('album sharing: the owner shares an album by email, the member sees it under "Shared with me", downloads it, uploads into it, and loses it on revoke', async ({ browser }) => {
  const op = ownerSession.page
  const mp = memberSession.page
  const inAlbum = [media.exifJpeg, media.rawPair.jpeg, media.rawPair.raw]

  // Owner: a new album with the JPEG and the RAW+JPEG pair, made through the UI.
  await op.goto('/albums')
  await op.getByRole('button', { name: 'New album', exact: true }).click()
  await op.getByRole('dialog', { name: 'New album' }).getByLabel('New album name').fill('Trip')
  await op.getByRole('button', { name: 'Create album' }).click()
  await expect(op.getByRole('heading', { level: 1, name: 'Trip' })).toBeVisible()
  await op.getByRole('link', { name: 'Add photos', exact: true }).click()
  await tile(op, 'sunset-exif').click()
  await tile(op, media.rawPair.stem).click()
  await op.getByRole('toolbar', { name: 'Selection actions' }).getByRole('button', { name: 'Add 2 photos' }).click()
  await expect(op.getByRole('heading', { level: 1, name: 'Trip' })).toBeVisible()
  await expect(op.getByRole('button', { name: /^Open / })).toHaveCount(2)
  const albumId = new URL(op.url()).pathname.split('/').pop()!

  // Owner: Share, by email, to someone with an account, who may add photos.
  await op.getByRole('button', { name: 'Share', exact: true }).click()
  const dialog = op.getByRole('dialog', { name: 'Share “Trip”' })
  await dialog.getByLabel('Email address').fill(member.email)
  await expect(dialog.getByRole('radio', { name: 'Can view' })).toBeChecked()
  await dialog.getByRole('radio', { name: 'Can add photos' }).check()
  await dialog.getByRole('button', { name: 'Share', exact: true }).click()
  await expect(dialog.locator('.share-result')).toHaveText(`Shared with ${member.name}`)
  const people = dialog.getByRole('region', { name: 'People with access' })
  await expect(people.getByText(member.name, { exact: true })).toBeVisible()
  await dialog.getByRole('button', { name: 'Done' }).click()
  await expect(op.getByRole('button', { name: 'Shared with 1 person' })).toBeVisible()

  // Member: Shared with me lists it with the owner's name and count; it opens read-only.
  await mp.goto('/')
  await mp.getByRole('navigation', { name: 'Library', exact: true }).getByRole('link', { name: 'Shared with me' }).click()
  const card = mp.getByRole('main').getByRole('link', { name: /Trip/ })
  await expect(card).toContainText(`Shared by ${owner.name}`)
  await expect(card).toContainText('2 photos')
  await card.click()
  await expect(mp).toHaveURL(new RegExp(`/shared/${albumId}$`))
  await expect(mp.getByRole('button', { name: /^Open / })).toHaveCount(2)
  await expect(mp.getByRole('button', { name: 'Rename album' })).toHaveCount(0)
  await expect(mp.getByRole('button', { name: 'Share', exact: true })).toHaveCount(0)
  await waitFor(
    mp,
    'the shared thumbnails load',
    () => mp.locator('.photo-card img').evaluateAll((imgs) => imgs.length === 2 && imgs.every((i) => (i as HTMLImageElement).naturalWidth > 0)),
    60_000,
  )

  // Member: the viewer's Download original is the file as uploaded; favorite and trash are not offered.
  const viewer = await openViewer(mp, 'sunset-exif')
  await expect(viewer.getByRole('button', { name: /^(Favorite|Move to Trash)$/ })).toHaveCount(0)
  expect(await downloaded(mp, 'Download original', media.exifJpeg.name)).toBe(media.exifJpeg.sha256)
  await closeViewer(mp)

  // Member: Download album is one ZIP through a download link, with every original byte for byte (the RAW too).
  const [download] = await Promise.all([mp.waitForEvent('download'), mp.getByRole('button', { name: 'Download album' }).click()])
  expect(new URL(download.url()).pathname).toMatch(/^\/api\/downloads\//)
  expect(download.suggestedFilename()).toBe('Trip.zip')
  const files = readZip(readFileSync((await download.path())!))
  for (const file of inAlbum) {
    const entry = [...files].find(([name]) => name.endsWith(file.name))
    expect(entry, `${file.name} is in the archive: ${[...files.keys()].join(', ')}`).toBeTruthy()
    expect(sha256(entry![1]), `${file.name} in the archive`).toBe(file.sha256)
  }
  expect(files.size).toBe(inAlbum.length)

  // Photos not in the album stay closed.
  expect((await mp.request.get(`/api/assets/${assetIds.get('big-scan')}/original`)).status()).toBe(404)

  // Member, as a contributor: "Upload to this album" uploads a new photo and adds it; the owner sees it in the album.
  const teamPhoto = join(mkdtempSync(join(tmpdir(), 'openphotos-e2e-team-')), 'team-photo.jpg')
  writeFileSync(teamPhoto, await renderJpeg(browser, 800, 600, 120, 'team'))
  const [chooser] = await Promise.all([mp.waitForEvent('filechooser'), mp.getByRole('button', { name: 'Upload to this album' }).click()])
  await chooser.setFiles(teamPhoto)
  await expect(tile(mp, 'team-photo')).toBeVisible({ timeout: 60_000 })
  await expect
    .poll(
      async () => {
        const listing = await op.request.get(`/api/assets?album=${albumId}`)
        return ((await listing.json()) as { items: AssetRow[] }).items.map((r) => r.fileName).sort()
      },
      { message: 'the owner lists the member’s photo in the album', timeout: 60_000 },
    )
    .toEqual(['DSC_0100.JPG', 'sunset-exif.jpg', 'team-photo.jpg'])
  // It stays in the member's library (contributed photos count against the contributor).
  expect((await listAssets(mp)).map((r) => r.fileName)).toEqual(['team-photo.jpg'])
  // The owner's open album page shows it too, through the live stream (a reload is the fallback).
  await waitFor(op, 'the owner sees the member’s photo', () => tile(op, 'team-photo').isVisible(), 30_000)

  // Owner: remove the member's access, after the confirmation.
  await op.getByRole('button', { name: 'Shared with 1 person' }).click()
  await op.getByRole('dialog', { name: 'Share “Trip”' }).getByRole('button', { name: `Remove ${member.name}` }).click()
  const confirm = op.getByRole('dialog', { name: `Remove ${member.name}?` })
  await expect(confirm).toContainText('They lose access immediately. Files they already downloaded stay with them.')
  await confirm.getByRole('button', { name: 'Remove access' }).click()
  await expect(op.getByRole('dialog', { name: 'Share “Trip”' })).toContainText('Not shared with anyone yet.')

  // Member: the album goes away (the event stream says so at once; a reload is the fallback) and is closed to them.
  const gone = mp.getByRole('heading', { name: 'This album is no longer shared with you' })
  await waitFor(mp, 'the album is gone for the member', () => gone.isVisible(), 30_000)
  // (Its photos are also in step 5b's album, still shared, so the check is on this album: no listing, no ZIP.)
  expect((await mp.request.get(`/api/albums/${albumId}`)).status()).toBe(404)
  const writes = { 'X-OpenPhotos-CSRF': '1', Origin: ORIGIN }
  expect((await mp.request.post('/api/downloads/links', { headers: writes, data: { albumId } })).status()).toBe(404)
  await mp.getByRole('link', { name: 'Go to Shared with me' }).click()
  await expect(mp.getByRole('link', { name: /Trip/ })).toHaveCount(0)
})

// --- 7. export, erase, import ----------------------------------------------------------------------

/** What an export has to bring back, by file name, since ids are new after an import. */
async function describeLibrary(page: Page) {
  type Row = AssetRow & { favorite: boolean; bytes: number; location: { lat: number; lon: number } | null; takenAt: { local: string | null; tzOffsetMin: number | null } }
  const rows = (await listAssets(page)) as Row[]
  const names = new Map(rows.map((r) => [r.id, r.fileName]))
  const albums = (await (await page.request.get('/api/albums')).json()) as Array<{ id: string; name: string; coverAssetId: string | null; createdAt: string }>
  const described = []
  for (const album of albums) {
    // The index in the album's own order: a header of 32 bytes, then 16 per id.
    const index = await page.request.post('/api/timeline/index', { headers: { 'X-OpenPhotos-CSRF': '1', Origin: ORIGIN }, data: { albumId: album.id, sort: 'album' } })
    expect(index.status()).toBe(200)
    const body = await index.body()
    const ids = Array.from({ length: body.readUInt32LE(8) }, (_, i) =>
      body.toString('hex', 32 + 16 * i, 48 + 16 * i).replace(/^(.{8})(.{4})(.{4})(.{4})(.{12})$/, '$1-$2-$3-$4-$5'),
    )
    // A photo the member added is not in the owner's export.
    const order = ids.flatMap((id) => names.get(id) ?? [])
    described.push({ name: album.name, createdAt: album.createdAt, cover: album.coverAssetId && names.get(album.coverAssetId), order })
  }
  const tags = new Map<string, string[]>()
  for (const r of rows) {
    const { items } = (await (await page.request.get(`/api/assets/${r.id}/tags`)).json()) as { items: Array<{ name: string }> }
    tags.set(r.id, items.map((tag) => tag.name))
  }
  return {
    photos: Object.fromEntries(
      rows.map((r) => [
        r.fileName,
        { bytes: r.bytes, favorite: r.favorite, pair: r.pair?.fileName ?? null, date: [r.takenAt.local, r.takenAt.tzOffsetMin], place: r.location && [r.location.lat, r.location.lon], tags: tags.get(r.id) },
      ]),
    ),
    albums: described.sort((a, b) => a.name.localeCompare(b.name)),
  }
}

test('export, erase, import: the library comes back as it was', async () => {
  test.setTimeout(15 * 60_000)
  const { page } = ownerSession
  const send = async (method: 'post' | 'put' | 'patch' | 'delete', path: string, data?: unknown) => {
    const response = await page.request[method](`/api${path}`, { headers: { 'X-OpenPhotos-CSRF': '1', Origin: ORIGIN }, data })
    expect(response.ok(), `${method} ${path}: ${await response.text()}`).toBe(true)
  }
  const [sunset, pair, forest] = [assetIds.get('sunset-exif')!, assetIds.get(media.rawPair.stem)!, assetIds.get('forest')!]
  const albums = (await (await page.request.get('/api/albums')).json()) as Array<{ id: string; name: string }>
  const holiday = albums.find((a) => a.name === 'Holiday')!

  await send('put', `/assets/${sunset}/favorite`)
  await send('post', '/tags/apply', { assetIds: [sunset, pair], add: ['Evening', 'Rock & <roll>'] })
  await send('patch', `/assets/${forest}`, { takenAt: { local: '1987-06-05T04:03:02', tzOffsetMin: 120 } })
  await send('patch', `/assets/${forest}/location`, { mode: 'set', lat: 48.8584, lon: 2.2945 })
  await send('post', `/albums/${holiday.id}/assets`, { assetIds: [forest] })
  await send('post', `/albums/${holiday.id}/order`, { assetIds: [forest], beforeId: null })
  await send('post', `/albums/${holiday.id}/order`, { assetIds: [pair], beforeId: sunset })
  await send('patch', `/albums/${holiday.id}`, { coverAssetId: forest })
  const before = await describeLibrary(page)
  expect(Object.keys(before.photos)).toHaveLength(5)
  expect(before.photos[media.rawPair.jpeg.name]?.tags).toEqual(['Evening', 'Rock & <roll>'])
  expect(before.albums.find((a) => a.name === 'Holiday')).toMatchObject({ cover: 'forest.png', order: [media.rawPair.jpeg.name, media.exifJpeg.name, 'forest.png'] })

  // Export everything, through the browser's own downloads.
  await page.goto('/account')
  await page.getByRole('link', { name: 'Export everything' }).click()
  const start = page.getByRole('button', { name: /browser’s downloads instead|^Start downloading/ })
  await expect(start).toBeEnabled()
  const [download] = await Promise.all([page.waitForEvent('download', { timeout: 60_000 }), start.click()])
  const file = test.info().outputPath('export.zip')
  await download.saveAs(file)
  await expect(page.getByText('The export was sent to your browser.')).toBeVisible({ timeout: 60_000 })

  // Erase every photo for good. One album goes too, the other stays, empty of the owner's photos.
  await send('post', '/assets/trash', { assetIds: Object.values(Object.fromEntries(assetIds)) })
  await send('post', '/trash/empty')
  await send('delete', `/albums/${holiday.id}`)
  expect((await describeLibrary(page)).photos).toEqual({})

  await page.goto('/import')
  await page.locator('.settings-page input[accept*=zip]').setInputFiles(file)
  await expect(page.getByText(/^6 photos and videos, .*, 2 albums$/)).toBeVisible()
  await page.getByRole('button', { name: 'Start the import' }).click()
  await expect(page.getByText('The import is complete.')).toBeVisible({ timeout: 8 * 60_000 })

  // The worker reads the files again: dates and places from them, and the RAW+JPEG pair.
  await expect.poll(() => describeLibrary(page), { timeout: 4 * 60_000, intervals: [3_000] }).toEqual(before)
  const again = (await listAssets(page)).find((r) => r.fileName === media.video.name)!
  const original = await page.request.get(`/api/assets/${again.id}/original`)
  expect(sha256(await original.body()), 'the video, byte for byte').toBe(media.video.sha256)
})

// --- 8. camera formats ------------------------------------------------------------------------------

test('camera formats: MXF and MPEG get a poster and play, and what ffmpeg cannot open is stored and says so', async () => {
  test.setTimeout(6 * 60_000)
  const { page } = ownerSession
  const { opened, stored } = makeCameraFiles(media.dir, state)
  await page.goto('/')
  await page.locator('input[type=file]').first().setInputFiles([...opened, ...stored].map((f) => f.path))
  await expect(page.getByText(/^Uploads finished/).first()).toBeVisible({ timeout: 2 * 60_000 })
  await expect(page.getByText('Uploads finished with errors')).toHaveCount(0)

  const states = async () => {
    const rows = await listAssets(page)
    return Object.fromEntries([...opened, ...stored].map((f) => {
      const row = rows.find((r) => r.fileName === f.name)
      return [f.name, row && [row.previewStatus, row.previewError, row.videoStatus]]
    }))
  }
  await expect.poll(states, { timeout: 3 * 60_000, intervals: [3_000] }).toEqual({
    'C0001.MXF': ['ready', null, 'ready'],
    'MOV001.MPG': ['ready', null, 'ready'],
    'A001_C001.mov': ['unsupported', 'format', 'ready'],
    'A002_C002.R3D': ['unsupported', 'format', 'ready'],
  })

  await page.reload()
  for (const f of stored) {
    const name = f.name.replace(/\.[^.]+$/, '')
    await expect(page.getByRole('button', { name: new RegExp(`^Open ${name}.*No preview for this file type`) }), 'the tile says it').toHaveCount(1)
    const dialog = await openViewer(page, name)
    await expect(dialog.getByRole('status').filter({ hasText: 'There is no preview of this file.' })).toBeVisible()
    await expect(dialog.locator('video')).toHaveCount(0)
    expect(await downloaded(page, 'Download original', f.name)).toBe(f.sha256)
    await closeViewer(page)
  }
})

// --- 9. forgot password --------------------------------------------------------------------------------

type Mail = { to: string[]; subject: string; text: string }

async function mails(to: string, subject: string): Promise<Mail[]> {
  const all = (await (await fetch(state.mailURL)).json()) as Mail[]
  return all.filter((mail) => mail.to.includes(to) && mail.subject === subject)
}

async function nextMail(to: string, subject: string): Promise<string> {
  await expect.poll(async () => (await mails(to, subject)).length, { message: `"${subject}" for ${to}`, timeout: 60_000 }).toBe(1)
  return (await mails(to, subject))[0]!.text
}

test('forgot password: the link comes by mail, sets a new password, and ends the old sessions', async ({ browser }) => {
  const ask = async (page: Page, email: string) => {
    await page.goto('/sign-in')
    await page.getByRole('link', { name: 'Forgot password?' }).click()
    // The sign-in page has an email field too: wait for this one.
    await page.locator('#forgot-email').fill(email)
    await page.getByRole('button', { name: 'Send me a link' }).click()
    await expect(page.locator('body')).toContainText('If there is an account with this address, a link is on its way. It works for one hour.')
  }
  const old = memberSession.page
  const signInStatus = async (password: string) => {
    const anonymous = await apiRequest.newContext({ baseURL: state.baseURL, ignoreHTTPSErrors: true })
    const response = await anonymous.post('/api/auth/sign-in/email', {
      headers: { 'X-OpenPhotos-CSRF': '1', Origin: ORIGIN },
      data: { email: member.email, password },
    })
    await anonymous.dispose()
    return response.status()
  }
  expect((await old.request.get('/api/me')).status()).toBe(200)

  const { context, page } = await open(browser)
  await ask(page, 'nobody@example.com')
  await ask(page, member.email)
  const text = await nextMail(member.email, 'Choose a new password for OpenPhotos')
  const link = /^https:\/\/\S+$/m.exec(text.slice(text.indexOf('open this link')))![0]
  expect(new URL(link).origin).toBe(ORIGIN)
  expect(new URL(link).pathname).toBe('/reset')
  expect(await mails('nobody@example.com', 'Choose a new password for OpenPhotos')).toEqual([])

  // Asking has changed nothing, and looking at the link does not either.
  await page.goto(link)
  await expect(page.getByRole('heading', { level: 1, name: 'Choose a new password' })).toBeVisible()
  await page.reload()
  await expect(page.getByText(`Set a new password for ${member.email}.`, { exact: false })).toBeVisible()
  expect((await old.request.get('/api/me')).status()).toBe(200)

  const before = member.password
  member.password = `member-${unique()}`
  await page.locator('#reset-password').fill(member.password)
  await page.locator('#reset-confirm').fill(member.password)
  await page.getByRole('button', { name: 'Set password and sign in' }).click()
  await expect(page.getByRole('button', { name: 'Upload', exact: true })).toBeVisible()
  expect(((await (await page.request.get('/api/me')).json()) as { email: string }).email).toBe(member.email)

  expect((await old.request.get('/api/me')).status(), 'the session from before').toBe(401)
  expect(await signInStatus(before), 'the old password').toBe(401)
  expect(await signInStatus(member.password), 'the new password').toBe(200)
  await context.close()

  const again = await open(browser)
  await again.page.goto(link)
  await expect(again.page.getByText('This link has already been used.')).toBeVisible()
  await again.context.close()
  expect(await nextMail(member.email, 'Your OpenPhotos password was changed')).not.toContain('/reset')
})

test('forgot password: the owner sees that mail works', async () => {
  const { page } = ownerSession
  await page.goto('/admin/users')
  await page.getByRole('button', { name: 'Send a test mail' }).click()
  await expect(page.getByRole('main')).toContainText(`The mail server took the mail for ${owner.email}.`, { timeout: 60_000 })
  expect(await nextMail(owner.email, 'Test mail from OpenPhotos')).toContain(ORIGIN)
})

// --- 10. no external requests -----------------------------------------------------------------------

test('nothing left the stack: no request to any other origin', () => {
  expect(foreignRequests).toEqual([])
})
