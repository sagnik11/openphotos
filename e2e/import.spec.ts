import { createHash } from 'node:crypto'
import { mkdirSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { expect, test, type Page, type Route } from '@playwright/test'
import { albumJson, makeZip, manifestJson, photoJson } from '../src/import/zipFixture'
import { expectNoSeriousViolations } from './a11y'
import { idOf, makeRow, mockLibrary } from './libraryMock'

// Importing (OP-064) against a mocked server: what was found before anything is sent, the photos, details and albums
// that go back, a reload in the middle, broken files and a plain folder. The contract is server/README.md, "Import".

const ALBUM = '01a29ec7-cd72-7e4d-a27b-7b20d131982d'
const content = (n: number) => `picture number ${n}`
const sha = (n: number) => createHash('sha256').update(content(n)).digest('hex')
const json = (route: Route, status: number, body: unknown) =>
  route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) }).catch(() => {})

type Mocked = {
  /** SHA-256 -> asset id. */
  library: Map<string, string>
  uploaded: string[]
  photos: Record<string, unknown>[]
  albums: Record<string, unknown>[]
  /** Uploads of these files get no answer. */
  hang: Set<string>
}

async function mockImports(page: Page, have: number[] = []): Promise<Mocked> {
  const m: Mocked = { library: new Map(have.map((n) => [sha(n), idOf(n)])), uploaded: [], photos: [], albums: [], hang: new Set() }
  const sessions = new Map<string, { fileName: string; size: number; sha256: string }>()
  await page.route(/\/api\/(uploads|imports)(\/|$|\?)/, async (route) => {
    const request = route.request()
    const { pathname } = new URL(request.url())
    if (pathname === '/api/uploads/check') {
      const { sha256 } = request.postDataJSON() as { sha256: string[] }
      return json(route, 200, { known: Object.fromEntries(sha256.flatMap((h) => (m.library.has(h) ? [[h, m.library.get(h)]] : []))) })
    }
    if (pathname === '/api/uploads') {
      if (request.method() === 'GET') return json(route, 200, [])
      const body = request.postDataJSON() as { fileName: string; size: number; sha256: string }
      const id = `up-${sessions.size + 1}`
      sessions.set(id, body)
      const upload = {
        id, state: 'uploading', fileName: body.fileName, size: body.size, mime: 'image/jpeg', kind: 'photo', isRaw: false, partSize: 1024 * 1024,
        partCount: 1, receivedParts: [], receivedBytes: 0, createdAt: new Date().toISOString(),
        expiresAt: new Date(Date.now() + 86_400_000).toISOString(), assetId: null, duplicate: false, failure: null,
      }
      return json(route, 201, { duplicate: false, assetId: null, upload })
    }
    const [, id, rest] = /^\/api\/uploads\/([^/]+)\/?(.*)$/.exec(pathname) ?? []
    const session = id ? sessions.get(id) : undefined
    if (session && rest === 'parts/1') {
      if (m.hang.has(session.fileName)) return
      return json(route, 200, { partNumber: 1, size: session.size, sha256: session.sha256, alreadyStored: false })
    }
    if (session && rest === 'complete') {
      const assetId = idOf(100 + m.library.size)
      m.library.set(session.sha256, assetId)
      m.uploaded.push(session.fileName)
      return json(route, 200, { state: 'complete', assetId, duplicate: false })
    }
    if (pathname === '/api/imports/photos') {
      const { photos } = request.postDataJSON() as { photos: Record<string, unknown>[] }
      m.photos.push(...photos)
      return json(route, 200, { found: photos.length })
    }
    if (pathname === '/api/imports/albums') {
      m.albums.push(request.postDataJSON() as Record<string, unknown>)
      return json(route, 200, { albumId: idOf(1, 'b'), added: 1 })
    }
    return json(route, 404, { detail: { code: 'not_found', message: 'Not found.' } })
  })
  return m
}

/** Part `n` of an export of `of` parts: one photo, the second a favorite with a corrected date, all in one album. */
async function exported(n: number, of: number) {
  const root = `openphotos-2026-12-22-part-0${n}`
  const file = `photos/2023-12/IMG_${n}.jpg`
  const mine = { favorite: true, takenAt: { local: '1987-06-05T04:03:02', tzOffsetMin: 120, utc: '1987-06-05T02:03:02Z', source: 'user' } }
  const files = {
    [`${root}/openphotos-export.json`]: manifestJson(n, of),
    [`${root}/README.txt`]: 'about',
    [`${root}/${file}`]: content(n),
    [`${root}/${file}.json`]: photoJson(sha(n), { fileName: `IMG_${n}.jpg`, ...(n === 2 ? mine : {}) }),
    [`${root}/albums/Goa.json`]: albumJson(ALBUM, 'Goa', [{ sha256: sha(n), position: null, addedAt: '2024-01-01T00:00:00Z', tie: n }], { cover: sha(2) }),
  }
  return { name: `part ${n} of ${of}.zip`, mimeType: 'application/zip', buffer: Buffer.from(await makeZip(files)) }
}

const chooseZips = (page: Page, files: Awaited<ReturnType<typeof exported>>[]) => page.locator('.settings-page input[accept*=zip]').setInputFiles(files)

test('from the Account page: shows what was found, uploads what is missing, and puts details and the album back', async ({ page }) => {
  await mockLibrary(page, [makeRow(1)])
  const m = await mockImports(page, [1])
  await page.goto('/account')
  await page.getByRole('link', { name: 'Import an export or a folder' }).click()
  await expect(page.getByRole('heading', { level: 1, name: 'Import photos' })).toBeVisible()
  await expect(page.getByText('Nothing is uploaded until you have seen what was found.')).toBeVisible()
  await expectNoSeriousViolations(page)

  await chooseZips(page, [await exported(1, 3), await exported(2, 3)])
  await expect(page.getByText('2 photos and videos, 32 byte, 1 album')).toBeVisible()
  await expect(page.getByText('This export has 3 parts, and part 3 is not here.')).toBeVisible()
  await expectNoSeriousViolations(page)
  expect(m.uploaded).toEqual([])

  await page.getByRole('button', { name: 'Start the import' }).click()
  await expect(page.getByText('The import is complete.')).toBeVisible()
  await expect(page.getByText('1 photo uploaded', { exact: true })).toBeVisible()
  await expect(page.getByText('1 photo was already in your library')).toBeVisible()
  await expect(page.getByText('1 of 1 album put back')).toBeVisible()
  await expectNoSeriousViolations(page)
  expect(m.uploaded).toEqual(['IMG_2.jpg'])
  const second = m.library.get(sha(2))
  expect(m.photos).toEqual([
    { assetId: second, favorite: true, takenAt: { local: '1987-06-05T04:03:02', tzOffsetMin: 120, utc: '1987-06-05T02:03:02Z' } },
  ])
  const added = { position: null, addedAt: '2024-01-01T00:00:00Z' }
  expect(m.albums).toEqual([
    {
      exportedId: ALBUM, name: 'Goa', createdAt: '2024-01-01T00:00:00Z', cover: second,
      photos: [{ assetId: idOf(1), ...added, tie: 1 }, { assetId: second, ...added, tie: 2 }],
    },
  ])
})

test('a reload in the middle: choosing the same files again uploads only the rest', async ({ page }) => {
  await mockLibrary(page, [makeRow(1)])
  const m = await mockImports(page)
  m.hang.add('IMG_2.jpg')
  const parts = [await exported(1, 2), await exported(2, 2)]
  await page.goto('/import')
  await chooseZips(page, parts)
  await page.getByRole('button', { name: 'Start the import' }).click()
  await expect(page.getByText('Uploading: 1 of 2 photos done')).toBeVisible()
  await expect(page.getByText('Keep this tab open until the import is done.')).toBeVisible()
  await expectNoSeriousViolations(page)
  expect(m.albums).toEqual([])

  await page.reload()
  m.hang.clear()
  await chooseZips(page, parts)
  await page.getByRole('button', { name: 'Start the import' }).click()
  await expect(page.getByText('The import is complete.')).toBeVisible()
  await expect(page.getByText('1 photo was already in your library')).toBeVisible()
  expect(m.uploaded).toEqual(['IMG_1.jpg', 'IMG_2.jpg'])
  expect(m.albums).toHaveLength(1)
})

test('stop and continue, while the rest of the app can be used', async ({ page }) => {
  await mockLibrary(page, [makeRow(1)])
  const m = await mockImports(page)
  m.hang.add('IMG_2.jpg')
  await page.goto('/import')
  await chooseZips(page, [await exported(1, 2), await exported(2, 2)])
  await page.getByRole('button', { name: 'Start the import' }).click()
  await expect(page.getByText('Uploading: 1 of 2 photos done')).toBeVisible()
  await page.getByRole('link', { name: 'Account', exact: true }).first().click()
  await page.getByRole('link', { name: 'Import an export or a folder' }).click()
  await page.getByRole('button', { name: 'Stop', exact: true }).click()
  await expect(page.getByText('The import was stopped: 1 of 2 photos are in your library.')).toBeVisible()
  m.hang.clear()
  await page.getByRole('button', { name: 'Continue the import' }).click()
  await expect(page.getByText('The import is complete.')).toBeVisible()
  expect(m.uploaded).toEqual(['IMG_1.jpg', 'IMG_2.jpg'])
})

test('a part that was not downloaded to the end is named, and the others can be imported', async ({ page }) => {
  await mockLibrary(page, [makeRow(1)])
  const m = await mockImports(page)
  const [whole, cut] = [await exported(1, 2), await exported(2, 2)]
  await page.goto('/import')
  await chooseZips(page, [whole, { ...cut, buffer: cut.buffer.subarray(0, 300) }])
  await expect(page.getByRole('alert')).toContainText('part 2 of 2.zip is damaged or was not downloaded to the end.')
  await expect(page.getByText('1 photo or video, 16 byte, 1 album')).toBeVisible()
  await expectNoSeriousViolations(page)
  await page.getByRole('button', { name: 'Start the import' }).click()
  await expect(page.getByText('The import is complete.')).toBeVisible()
  expect(m.uploaded).toEqual(['IMG_1.jpg'])
})

test('a folder of photos with XMP files from another program', async ({ page }, info) => {
  await mockLibrary(page, [makeRow(1)])
  const m = await mockImports(page)
  const folder = join(info.outputDir, 'Trip')
  mkdirSync(folder, { recursive: true })
  writeFileSync(join(folder, 'IMG_7.jpg'), content(7))
  writeFileSync(join(folder, 'notes.pdf'), 'x')
  writeFileSync(
    join(folder, 'IMG_7.xmp'),
    `<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:Description
      xmlns:exif="http://ns.adobe.com/exif/1.0/" exif:DateTimeOriginal="2001-02-03T04:05:06" exif:GPSLatitude="15,30N" exif:GPSLongitude="73,45E"/></rdf:RDF></x:xmpmeta>`,
  )
  await page.goto('/import')
  await page.locator('.settings-page input[webkitdirectory]').setInputFiles(folder)
  await expect(page.getByText('1 photo or video, 16 byte, no albums')).toBeVisible()
  await expect(page.getByText('1 other file is not a photo or video.')).toBeVisible()
  await page.getByRole('button', { name: 'Start the import' }).click()
  await expect(page.getByText('The import is complete.')).toBeVisible()
  expect(m.uploaded).toEqual(['IMG_7.jpg'])
  expect(m.photos).toEqual([
    {
      assetId: m.library.get(sha(7)),
      takenAt: { local: '2001-02-03T04:05:06', tzOffsetMin: null, utc: null },
      location: { lat: 15.5, lon: 73.75, alt: null },
    },
  ])
})
