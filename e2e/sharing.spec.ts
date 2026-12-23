import { expect as baseExpect, test, type Page } from '@playwright/test'
import { expectNoSeriousViolations } from './a11y'
import { idOf, library, makeRow, mockLibrary } from './libraryMock'
import { mockSharing } from './sharingMock'

// Sharing albums by email, Shared with me and ZIP downloads (SHR-4/SHR-5 client), against the mocked server.

const expect = baseExpect.configure({ timeout: 15_000 })
test.describe.configure({ timeout: 90_000 })

const toast = (page: Page) => page.locator('.toast')
const bar = (page: Page) => page.getByRole('toolbar', { name: 'Selection actions' })
const shareDialog = (page: Page) => page.getByRole('dialog', { name: 'Share “Goa”' })
const people = (page: Page) => shareDialog(page).getByRole('region', { name: 'People with access' })

async function ownerWithAlbum(page: Page, options: { fresh?: boolean; smtp?: boolean } = {}) {
  const m = await mockLibrary(page, library(3))
  m.albums.push({ id: 'al1', name: 'Goa', members: new Set([idOf(1), idOf(2)]) })
  const sharing = await mockSharing(page, m, options)
  return { m, sharing }
}

async function openShare(page: Page) {
  await page.goto('/albums/al1')
  await page.getByRole('button', { name: 'Share', exact: true }).click()
  await expect(shareDialog(page)).toBeVisible()
}

test('share with someone who has an account, change their role, and remove them after a confirmation', async ({ page }) => {
  const { sharing } = await ownerWithAlbum(page)
  await page.goto('/albums/al1')
  // The owner can upload straight into the album.
  await expect(page.getByRole('button', { name: 'Upload to this album' })).toBeVisible()
  await openShare(page)
  await expect(people(page)).toContainText('Not shared with anyone yet.')
  await expectNoSeriousViolations(page)

  await shareDialog(page).getByLabel('Email address').fill('Ana@Example.com')
  // Viewer is the default; the contributor choice says what it is for.
  await expect(shareDialog(page).getByRole('radio', { name: 'Can view' })).toBeChecked()
  await expect(shareDialog(page).getByRole('radio', { name: 'Can add photos' })).toHaveAccessibleDescription(/Good for colleagues/)
  await shareDialog(page).getByRole('button', { name: 'Share', exact: true }).click()
  await expect(shareDialog(page).locator('.share-result')).toHaveText('Shared with Ana Lima')
  await expect(people(page).getByText('Ana Lima', { exact: true })).toBeVisible()
  expect(sharing.shares.get('al1')!.map((s) => [s.email, s.role, s.status])).toEqual([['ana@example.com', 'viewer', 'active']])

  await people(page).getByLabel('What Ana Lima can do').selectOption({ label: 'Can add photos' })
  await expect.poll(() => sharing.shares.get('al1')![0]!.role).toBe('contributor')

  await shareDialog(page).getByRole('button', { name: 'Done' }).click()
  // The header shows who it is shared with.
  await expect(page.getByRole('button', { name: 'Shared with 1 person' })).toHaveText('AL')

  await page.getByRole('button', { name: 'Shared with 1 person' }).click()
  await people(page).getByRole('button', { name: 'Remove Ana Lima' }).click()
  const confirm = page.getByRole('dialog', { name: 'Remove Ana Lima?' })
  await expect(confirm).toContainText('They lose access immediately. Files they already downloaded stay with them.')
  await expectNoSeriousViolations(page)
  await confirm.getByRole('button', { name: 'Remove access' }).click()
  await expect(people(page)).toContainText('Not shared with anyone yet.')
  expect(sharing.shares.get('al1')).toEqual([])
  await shareDialog(page).getByRole('button', { name: 'Done' }).click()
  await expect(page.getByRole('button', { name: /^Shared with/ })).toHaveCount(0)
})

test('share with a new email: the invite link to copy, its expiry, and a new link with Copy link again', async ({ page, browserName }) => {
  const { sharing } = await ownerWithAlbum(page)
  if (browserName === 'chromium') await page.context().grantPermissions(['clipboard-read', 'clipboard-write'])
  await openShare(page)
  await shareDialog(page).getByLabel('Email address').fill('new@example.com')
  await shareDialog(page).getByRole('radio', { name: 'Can add photos' }).check()
  await shareDialog(page).getByRole('button', { name: 'Share', exact: true }).click()

  const link = shareDialog(page).getByRole('textbox', { name: 'Sign-up link for new@example.com' })
  await expect(link).toHaveValue('http://127.0.0.1:4173/invite#invite-1')
  await expect(shareDialog(page)).toContainText('new@example.com doesn’t have an account yet.')
  await expect(shareDialog(page)).toContainText('They’ll need to create an account with this email; the link expires Dec 28, 2026.')
  await expect(shareDialog(page)).toContainText('Send them this link yourself.')
  await expect(people(page)).toContainText('Invited')
  await expect(people(page)).toContainText('Link expires Dec 28, 2026.')
  if (browserName === 'chromium') {
    await shareDialog(page).getByRole('button', { name: 'Copy link', exact: true }).click()
    await expect(shareDialog(page).getByText('Copied')).toBeVisible()
    expect(await page.evaluate(() => navigator.clipboard.readText())).toBe('http://127.0.0.1:4173/invite#invite-1')
  }
  await expectNoSeriousViolations(page)

  // The server shows a link only once: copying again shares again, which makes a new link.
  await people(page).getByRole('button', { name: 'Copy link again for new@example.com' }).click()
  await expect(people(page).getByRole('textbox', { name: 'Sign-up link for new@example.com' })).toHaveValue('http://127.0.0.1:4173/invite#invite-2')
  await expect(people(page)).toContainText('This is a new link; the one you sent before no longer works.')
  expect(sharing.invites).toBe(2)
  expect(sharing.shares.get('al1')!.map((s) => [s.email, s.role, s.status])).toEqual([['new@example.com', 'contributor', 'pending']])
})

test('with mail configured, the invite says the email was sent', async ({ page }) => {
  await ownerWithAlbum(page, { smtp: true })
  await openShare(page)
  await shareDialog(page).getByLabel('Email address').fill('new@example.com')
  await shareDialog(page).getByRole('button', { name: 'Share', exact: true }).click()
  await expect(shareDialog(page)).toContainText('Email sent.')
})

test('error codes get clear messages', async ({ page }) => {
  const { sharing } = await ownerWithAlbum(page)
  sharing.errors.set('nobody@example.com', { status: 403, code: 'invite_required' })
  sharing.errors.set('fast@example.com', { status: 429, code: 'rate_limited', retryAfter: '20' })
  await openShare(page)
  const email = shareDialog(page).getByLabel('Email address')
  const submit = shareDialog(page).getByRole('button', { name: 'Share', exact: true })

  await submit.click()
  await expect(shareDialog(page)).toContainText('Enter the email address of the person to share with.')
  await email.fill('not an email')
  await submit.click()
  await expect(shareDialog(page)).toContainText('Enter an email address like name@example.com.')
  await expect(email).toHaveAttribute('aria-invalid', 'true')
  await expectNoSeriousViolations(page)

  await email.fill('m@example.com')
  await submit.click()
  await expect(shareDialog(page)).toContainText('That is your own email address.')
  await email.fill('nobody@example.com')
  await submit.click()
  await expect(shareDialog(page)).toContainText('No account uses this email yet. Ask an admin of this server to invite them, then share again.')
  await email.fill('fast@example.com')
  await submit.click()
  await expect(shareDialog(page).getByRole('alert')).toHaveText('Too many attempts. Try again in 20 seconds.')
})

test('an invite with an old session: sign in again, come back to the album and the share goes through', async ({ page }) => {
  const { sharing } = await ownerWithAlbum(page, { fresh: false })
  await openShare(page)
  await shareDialog(page).getByLabel('Email address').fill('new@example.com')
  await shareDialog(page).getByRole('button', { name: 'Share', exact: true }).click()
  await expect(shareDialog(page)).toContainText('Inviting someone new needs a recent sign-in.')
  expect(sharing.shares.get('al1')).toEqual([])
  await shareDialog(page).getByRole('button', { name: 'Sign in again' }).click()

  await expect(page).toHaveURL(/\/sign-in\?next=%2Falbums%2Fal1$/)
  await expect(page.getByText('For your security, sign in again to continue.')).toBeVisible()
  await page.getByLabel('Email', { exact: true }).fill('m@example.com')
  await page.getByLabel('Password', { exact: true }).fill('correct horse battery')
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()

  await expect(page).toHaveURL(/\/albums\/al1$/)
  await expect(shareDialog(page)).toBeVisible()
  await expect(shareDialog(page).getByRole('textbox', { name: 'Sign-up link for new@example.com' })).toHaveValue('http://127.0.0.1:4173/invite#invite-1')
  expect(sharing.shares.get('al1')!.map((s) => s.email)).toEqual(['new@example.com'])
})

test.describe('Shared with me', () => {
  const olive = (n: number) => makeRow(n, { id: idOf(n, 'o'), fileName: `OLIVE_${n}.jpg`, mine: false, ownerName: 'Olive Owner' })

  async function recipient(page: Page, role: 'viewer' | 'contributor') {
    const m = await mockLibrary(page, [makeRow(1, { fileName: 'MINE_0001.jpg' })])
    const sharing = await mockSharing(page, m)
    sharing.sharedWithMe.push({
      id: 'sh1',
      name: 'Wedding',
      ownerName: 'Olive Owner',
      role,
      // Olive's photos: in her library, not the recipient's (the index marks them foreign).
      rows: [olive(12), olive(11)],
    })
    return { m, sharing }
  }

  test('the list, a read-only album for a viewer, downloads, live revoke and leaving', async ({ page }) => {
    const { sharing } = await recipient(page, 'viewer')
    await page.goto('/')
    await page.getByRole('navigation', { name: 'Library', exact: true }).getByRole('link', { name: 'Shared with me' }).click()
    await expect(page.getByRole('heading', { level: 1, name: 'Shared with me' })).toBeVisible()
    await expect(page.getByRole('note', { name: 'Albums people share with you' })).toBeVisible()
    const card = page.getByRole('main').getByRole('link', { name: /Wedding/ })
    await expect(card).toContainText('Shared by Olive Owner')
    await expect(card).toContainText('2 photos')
    await expect(card).toContainText('Can view')
    await expectNoSeriousViolations(page)
    await page.getByRole('button', { name: 'Got it' }).click()
    await expect(page.getByRole('note')).toHaveCount(0)

    await card.click()
    await expect(page).toHaveURL(/\/shared\/sh1$/)
    await expect(page.getByRole('heading', { level: 1, name: 'Wedding' })).toBeVisible()
    await expect(page.getByRole('button', { name: /^Open / })).toHaveCount(2)
    for (const name of ['Rename album', 'Delete album', 'Share', 'Upload to this album']) await expect(page.getByRole('button', { name, exact: true })).toHaveCount(0)
    await expect(page.getByRole('link', { name: 'Add photos' })).toHaveCount(0)
    await expectNoSeriousViolations(page)

    // Selection: download only.
    await page.getByRole('checkbox', { name: 'Select OLIVE_12' }).click()
    await expect(bar(page).getByRole('button')).toHaveText(['Download', ''])
    await page.keyboard.press('Escape')

    // The viewer: Download original works; favorite, trash and add to album are not offered.
    await page.getByRole('button', { name: 'Open OLIVE_11' }).click()
    const viewer = page.getByRole('dialog', { name: 'OLIVE_11' })
    await expect(viewer.getByRole('link', { name: 'Download original' })).toBeVisible()
    await expect(viewer.getByRole('button', { name: /^(Favorite|Move to Trash|Add to album)$/ })).toHaveCount(0)
    const original = page.waitForEvent('download')
    await viewer.getByRole('link', { name: 'Download original' }).click()
    expect(new URL((await original).url()).pathname).toBe(`/api/assets/${idOf(11, 'o')}/original`)
    await viewer.getByRole('button', { name: 'Close photo' }).click()

    // Download album: one ZIP through a link, as for the owner.
    await page.getByRole('button', { name: 'Download album' }).click()
    await expect.poll(() => sharing.zips.length).toBe(1)
    expect(sharing.links).toEqual([{ albumId: 'sh1' }])

    // The owner stops sharing: the live stream says so and the album goes away.
    sharing.revoke('sh1')
    await expect(page.getByRole('heading', { name: 'This album is no longer shared with you' })).toBeVisible()
    await page.getByRole('link', { name: 'Go to Shared with me' }).click()
    await expect(page.getByText('Nothing shared with you yet')).toBeVisible()

    // A new share arrives live.
    sharing.sharedWithMe.push({ id: 'sh2', name: 'Lisbon', ownerName: 'Olive Owner', role: 'viewer', rows: [] })
    sharing.events.push({ album: 'sh2', entity: 'share', id: 'x', op: 'upsert' })
    await expect(page.getByRole('link', { name: /Lisbon/ })).toBeVisible()

    // Leaving asks first.
    await page.getByRole('link', { name: /Lisbon/ }).click()
    await page.getByRole('button', { name: 'Leave album' }).click()
    const confirm = page.getByRole('dialog', { name: 'Leave “Lisbon”?' })
    await expect(confirm).toContainText('Olive Owner can share it with you again.')
    await confirm.getByRole('button', { name: 'Leave album' }).click()
    await expect(page).toHaveURL(/\/shared$/)
    await expect(toast(page)).toContainText('You left Lisbon')
    await expect(page.getByText('Nothing shared with you yet')).toBeVisible()
    expect(sharing.sharedWithMe).toEqual([])
  })

  test('a contributor uploads straight into the shared album, by the picker and by dropping; the owner sees the photos live', async ({ page, browser }) => {
    const { sharing } = await recipient(page, 'contributor')

    // The owner, in another browser with its own mocked server holding the same album.
    const ownerContext = await browser.newContext({ baseURL: test.info().project.use.baseURL })
    const ownerPage = await ownerContext.newPage()
    const om = await mockLibrary(ownerPage, [makeRow(12, { id: idOf(12, 'o'), fileName: 'OLIVE_12.jpg' }), makeRow(11, { id: idOf(11, 'o'), fileName: 'OLIVE_11.jpg' })])
    om.albums.push({ id: 'sh1', name: 'Wedding', members: new Set([idOf(12, 'o'), idOf(11, 'o')]) })
    const ownerSharing = await mockSharing(ownerPage, om)
    // What the contributor adds reaches the owner as the server would send it: an `album` event on the live stream.
    sharing.onContributed = (albumId, rows) => {
      for (const row of rows) {
        om.rows.push({ ...row })
        om.albums[0]!.members.add(row.id)
        ownerSharing.events.push({ album: albumId, entity: 'asset', id: row.id, op: 'upsert' })
      }
    }
    await ownerPage.goto('/albums/sh1')
    const ownerTiles = ownerPage.getByRole('button', { name: /^Open / })
    await expect(ownerTiles).toHaveCount(2)

    await page.goto('/shared/sh1')
    const tiles = page.getByRole('button', { name: /^Open / })
    await expect(tiles).toHaveCount(2)
    await expectNoSeriousViolations(page)

    // The picker: two files. (The mocked server knows every file already, so both finish as duplicates of an
    // asset in the contributor's library, which is what goes into the album.)
    const chooser = page.waitForEvent('filechooser')
    await page.getByRole('button', { name: 'Upload to this album' }).click()
    await (await chooser).setFiles([
      { name: 'TEAM_1.jpg', mimeType: 'image/jpeg', buffer: Buffer.alloc(2000, 1) },
      { name: 'TEAM_2.jpg', mimeType: 'image/jpeg', buffer: Buffer.alloc(2000, 2) },
    ])
    // Leaving the album at once does not stop the adds.
    await page.getByRole('navigation', { name: 'Library', exact: true }).getByRole('link', { name: 'Photos', exact: true }).click()
    await expect.poll(() => sharing.contributed.flatMap((c) => c.assetIds).length).toBe(2)
    // Both in one request.
    expect(sharing.contributed).toHaveLength(1)
    await expect(ownerTiles).toHaveCount(4)
    await expect(ownerPage.getByRole('button', { name: 'Open TEAM_1' })).toBeVisible()

    await page.getByRole('navigation', { name: 'Library', exact: true }).getByRole('link', { name: 'Shared with me' }).click()
    await page.getByRole('main').getByRole('link', { name: /Wedding/ }).click()
    await expect(tiles).toHaveCount(4)

    // Dropping files on the album page uploads into the album.
    const dropped = await page.evaluateHandle(() => {
      const data = new DataTransfer()
      data.items.add(new File([new Uint8Array(1000)], 'TEAM_3.jpg', { type: 'image/jpeg' }))
      return data
    })
    await page.dispatchEvent('body', 'dragenter', { dataTransfer: dropped })
    await expect(page.getByRole('status').filter({ hasText: 'Drop to upload to Wedding' })).toBeVisible()
    await page.dispatchEvent('body', 'dragover', { dataTransfer: dropped })
    await page.dispatchEvent('body', 'drop', { dataTransfer: dropped })
    await expect(tiles).toHaveCount(5)
    await expect(ownerTiles).toHaveCount(5)
    expect(sharing.contributed).toHaveLength(2)

    // Elsewhere, a drop goes to the library only.
    await page.getByRole('navigation', { name: 'Library', exact: true }).getByRole('link', { name: 'Photos', exact: true }).click()
    await page.dispatchEvent('body', 'dragenter', { dataTransfer: dropped })
    await expect(page.getByRole('status').filter({ hasText: 'Drop to upload' })).not.toContainText('Wedding')
    await page.dispatchEvent('body', 'drop', { dataTransfer: dropped })
    await expect(page.getByRole('region', { name: 'Uploads finished' })).toBeVisible()
    await page.waitForTimeout(1_000)
    expect(sharing.contributed).toHaveLength(2)
    await ownerContext.close()
  })

  test('a contributor adds photos from their own library; counts update', async ({ page }) => {
    const { sharing } = await recipient(page, 'contributor')
    await page.goto('/shared')
    await expect(page.getByRole('main').getByRole('link', { name: /Wedding/ })).toContainText('Can add photos')
    await page.getByRole('main').getByRole('link', { name: /Wedding/ }).click()
    await page.getByRole('link', { name: 'Add photos', exact: true }).click()
    await expect(page).toHaveURL(/\/shared\/sh1\/add$/)
    await expect(page.getByRole('heading', { level: 1, name: 'Add photos to Wedding' })).toBeVisible()
    await page.getByRole('button', { name: 'Open MINE_0001' }).click()
    await bar(page).getByRole('button', { name: 'Add 1 photo' }).click()
    await expect(page).toHaveURL(/\/shared\/sh1$/)
    await expect(toast(page)).toContainText('Added 1 photo to Wedding')
    await expect(page.getByRole('button', { name: /^Open / })).toHaveCount(3)
    await expect(page.getByText('3 photos', { exact: true })).toBeVisible()
    expect(sharing.sharedWithMe[0]!.rows.map((r) => r.id)).toContain(idOf(1))

    // Others' photos cannot be taken out: with one of them selected, Remove says why instead.
    await page.getByRole('checkbox', { name: 'Select OLIVE_12' }).click()
    const remove = bar(page).getByRole('button', { name: 'Remove from album' })
    await expect(remove).toHaveAttribute('aria-disabled', 'true')
    await expect(remove).toHaveAttribute('title', 'You can remove only photos you added. Select just your own.')
  })

  test('the share mail links to /albums/:id; it opens the shared album', async ({ page }) => {
    await recipient(page, 'viewer')
    await page.goto('/albums/sh1')
    await expect(page).toHaveURL(/\/shared\/sh1$/)
    await expect(page.getByRole('heading', { level: 1, name: 'Wedding' })).toBeVisible()
  })

  test.describe('phone 375px', () => {
    test.use({ viewport: { width: 375, height: 812 } })

    test('Shared is in the tab bar, with 44px targets', async ({ page }) => {
      await recipient(page, 'viewer')
      await page.goto('/')
      const tabs = page.getByRole('navigation', { name: 'Library tabs' })
      await expect(tabs.getByRole('link')).toHaveCount(6)
      for (const link of await tabs.getByRole('link').all()) {
        const box = (await link.boundingBox())!
        expect(box.width).toBeGreaterThanOrEqual(44)
        expect(box.height).toBeGreaterThanOrEqual(44)
      }
      await tabs.getByRole('link', { name: 'Shared' }).click()
      await expect(page.getByRole('heading', { level: 1, name: 'Shared with me' })).toBeVisible()
      await expect(tabs.getByRole('link', { name: 'Shared' })).toHaveAttribute('aria-current', 'page')
      await expectNoSeriousViolations(page)
    })
  })
})

test('a server without the ZIP endpoint: several files download one at a time', async ({ page }) => {
  const m = await mockLibrary(page, library(3))
  await page.route('**/api/downloads/links', (route) => route.fulfill({ status: 404, contentType: 'application/json', body: '{"detail":"Not Found"}' }))
  await page.goto('/')
  await page.getByRole('checkbox', { name: 'Select IMG_0003' }).click()
  await page.getByRole('checkbox', { name: 'Select IMG_0002' }).click()
  await bar(page).getByRole('button', { name: 'Download' }).click()
  await expect.poll(() => m.downloads.map((d) => d.id)).toEqual([idOf(3), idOf(2)])
  expect(m.downloads[1]!.at - m.downloads[0]!.at).toBeGreaterThanOrEqual(350)
})

test('locations are included only when the owner says so, and files that cannot be cleaned need a choice', async ({ page }) => {
  const { sharing } = await ownerWithAlbum(page)
  sharing.notRemovable.set('al1', 2)
  await openShare(page)
  const include = shareDialog(page).getByRole('checkbox', { name: 'Include location', exact: true })
  await expect(include).not.toBeChecked()
  await expect(include).toHaveAccessibleDescription(/not where they were taken: it isn’t shown, and it is removed from the files they download/)
  await expect(shareDialog(page).getByText(/can’t be removed from 2 of your files here/)).toBeVisible()
  await expectNoSeriousViolations(page)

  await shareDialog(page).getByLabel('Email address').fill('ana@example.com')
  await shareDialog(page).getByRole('button', { name: 'Share', exact: true }).click()
  const ana = people(page).getByRole('checkbox', { name: 'Include location for Ana Lima' })
  await expect(ana).not.toBeChecked()
  const anyway = people(page).getByRole('checkbox', { name: 'Allow those downloads anyway, location included, for Ana Lima' })
  // The box follows the server's answer, so `click` and look, not `check`.
  await anyway.click()
  await expect(anyway).toBeChecked()
  await expect.poll(() => sharing.shares.get('al1')![0]).toMatchObject({ includeLocation: false, sendUncleaned: true })
  await ana.click()
  await expect(ana).toBeChecked()
  await expect.poll(() => sharing.shares.get('al1')![0]).toMatchObject({ includeLocation: true, role: 'viewer' })
  // Everything is sent as it is now, so there is no second question.
  await expect(anyway).toHaveCount(0)
  await expectNoSeriousViolations(page)
})

test('a contributor chooses for their own photos, and refused files are explained', async ({ page }) => {
  const m = await mockLibrary(page, library(2))
  const sharing = await mockSharing(page, m)
  const theirs = [11, 12, 13].map((n) => makeRow(n, { fileName: `THEIRS_${n}.jpg`, mine: false, ownerName: 'Olive' }))
  sharing.sharedWithMe.push({ id: 'sh1', name: 'Wedding', ownerName: 'Olive', role: 'contributor', rows: [...theirs, m.rows[0]!] })
  sharing.refused.add(theirs[0]!.id)
  await page.goto('/shared/sh1')

  await page.getByRole('button', { name: 'Location of your photos' }).click()
  const dialog = page.getByRole('dialog', { name: 'Location of your photos in “Wedding”' })
  const include = dialog.getByRole('checkbox', { name: 'Include location' })
  await expect(include).not.toBeChecked()
  await expectNoSeriousViolations(page)
  await include.click()
  await expect(include).toBeChecked()
  expect(sharing.ownLocation.get('sh1')).toMatchObject({ includeLocation: true, sendUncleaned: false })
  await dialog.getByRole('button', { name: 'Done' }).click()

  await page.getByRole('button', { name: 'Open THEIRS_11' }).click()
  await page.getByRole('dialog', { name: 'THEIRS_11' }).getByRole('link', { name: 'Download original' }).click()
  await expect(toast(page)).toContainText('The location can’t be removed from this file type, so the file isn’t shared.')
  await page.keyboard.press('Escape')

  await page.getByRole('button', { name: 'Download album' }).click()
  await expect(toast(page)).toContainText('1 file is not in the ZIP')
  await expect.poll(() => sharing.zips.length).toBe(1)
})
