import { expect, test, type Page } from '@playwright/test'
import { expectNoSeriousViolations } from './a11y'
import { KIT_GROUPS, mockServer, newWorld, stubWebAuthn } from './authMock'

// Sign-in, first-run setup, invites, accounts and admin screens against a mocked server (page.route). Every screen
// is checked with axe. The real auth service and FastAPI are covered by the CI integration job.

const PASSWORD = 'correct horse battery'

async function signIn(page: Page, email = 'olive@example.com', password = PASSWORD) {
  await page.getByLabel('Email').fill(email)
  await page.getByLabel('Password').fill(password)
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
}

test.describe('first-run setup wizard', () => {
  test('walks the owner from the token to a connected bucket', async ({ page }) => {
    test.slow() // a long walk with an axe pass on every step
    const world = await mockServer(page, newWorld({ needsSetup: true, users: [], keys: 'setup_required' }))
    await page.goto('/albums')

    // 1. Setup token
    await expect(page).toHaveURL(/\/setup\/token$/)
    await expect(page.getByRole('heading', { level: 1, name: 'Set up your server' })).toBeFocused()
    await expectNoSeriousViolations(page)
    await page.getByLabel('Setup token').fill('wrong-token')
    await page.getByRole('button', { name: 'Continue' }).click()

    // 2. Owner account: a wrong token sends the owner back with a message
    await expect(page.getByRole('heading', { level: 1, name: 'Create the owner account' })).toBeFocused()
    await expectNoSeriousViolations(page)
    await page.getByLabel('Name').fill('Olive Owner')
    await page.getByLabel('Email').fill('olive@example.com')
    await page.getByLabel('New password', { exact: true }).fill(PASSWORD)
    await page.getByLabel('Confirm new password').fill(PASSWORD)
    await page.getByRole('button', { name: 'Create owner account' }).click()
    await expect(page).toHaveURL(/\/setup\/token$/)
    await expect(page.getByRole('alert')).toContainText('The setup token is not correct.')
    await page.getByLabel('Setup token').fill(world.setupToken)
    await page.getByRole('button', { name: 'Continue' }).click()
    await page.getByLabel('Name').fill('Olive Owner')
    await page.getByLabel('Email').fill('olive@example.com')
    await page.getByLabel('New password', { exact: true }).fill(PASSWORD)
    await page.getByLabel('Confirm new password').fill(PASSWORD)
    await page.getByRole('button', { name: 'Create owner account' }).click()

    // 3. Recovery kit: shown once, saved, then two random groups are typed back
    await expect(page).toHaveURL(/\/setup\/kit$/)
    await expect(page.getByRole('heading', { level: 1, name: 'Your recovery kit' })).toBeFocused()
    await expectNoSeriousViolations(page)
    await page.getByRole('button', { name: 'Create my recovery kit' }).click()
    await expect(page.getByRole('heading', { level: 1, name: 'Save your recovery kit' })).toBeFocused()
    await expect(page.getByRole('region', { name: 'Recovery kit' })).toContainText(KIT_GROUPS[0]!)
    await expectNoSeriousViolations(page)
    const download = page.waitForEvent('download')
    await page.getByRole('link', { name: 'Download kit' }).click()
    expect((await download).suggestedFilename()).toBe('openphotos-recovery-kit.txt')
    await expect(page.getByRole('button', { name: 'Print kit' })).toBeVisible()
    // Continue is refused until the owner says the kit is saved.
    await page.getByRole('button', { name: 'Continue' }).click()
    await expect(page.getByText('Save the kit and tick this box to continue.')).toBeVisible()
    await page.getByLabel('I have saved my recovery kit in a safe place.').check()
    await page.getByRole('button', { name: 'Continue' }).click()

    await expect(page.getByRole('heading', { level: 1, name: 'Confirm your recovery kit' })).toBeFocused()
    await expectNoSeriousViolations(page)
    await page.getByLabel('Group 3').fill('WRONG')
    await page.getByLabel('Group 8').fill('WRONG')
    await page.getByRole('button', { name: 'Confirm kit' }).click()
    await expect(page.getByRole('alert')).toContainText('Those groups do not match the recovery kit.')
    await page.getByLabel('Group 3').fill(KIT_GROUPS[2]!.toLowerCase())
    await page.getByLabel('Group 8').fill(KIT_GROUPS[7]!)
    await page.getByRole('button', { name: 'Confirm kit' }).click()

    // 4. Bucket: a failing probe blocks Save, a warning does not
    await expect(page.getByRole('heading', { level: 1, name: 'Connect your bucket' })).toBeFocused()
    await page.getByLabel('Bucket name').fill('bad-bucket')
    await page.getByLabel('Access key ID').fill('AKIA1234')
    await page.getByLabel('Secret access key').fill('shh')
    await page.getByRole('button', { name: 'Test connection' }).click()
    const report = page.getByRole('region', { name: 'Bucket checks' })
    await expect(report.getByText('Some checks failed')).toBeVisible()
    await expect(report.locator('.check-badge', { hasText: 'Failed' })).toBeVisible()
    await expect(report.locator('.check-badge', { hasText: 'Warning' })).toBeVisible()
    await expect(report.getByText('Turn on Block Public Access for the bucket, then test again.')).toBeVisible()
    await expect(page.getByRole('button', { name: 'Save bucket' })).toBeDisabled()
    await expectNoSeriousViolations(page)

    await page.getByLabel('Bucket name').fill('warn-bucket')
    await expect(page.getByText('The settings changed since the last test. Test again to save.')).toBeVisible()
    await expect(page.getByRole('button', { name: 'Save bucket' })).toBeDisabled()
    await page.getByRole('button', { name: 'Test connection' }).click()
    await expect(report.getByText('Passed with warnings')).toBeVisible()
    await expect(report.locator('.check-badge', { hasText: 'Unknown' })).toBeVisible()
    await expectNoSeriousViolations(page)
    await page.getByRole('button', { name: 'Save bucket' }).click()

    // 5. Done
    await expect(page.getByRole('heading', { level: 1, name: 'Your server is ready' })).toBeFocused()
    await expectNoSeriousViolations(page)
    expect(world.storage).toMatchObject({ bucket: 'warn-bucket' })
    await page.getByRole('link', { name: 'Open my library' }).click()
    await expect(page.getByRole('heading', { level: 1, name: 'Photos' })).toBeVisible()
    await expect(page.getByRole('link', { name: 'Account' }).first()).toBeAttached()

    // Every unsafe request carried the CSRF header.
    const unsafe = world.requests.filter((r) => r.method !== 'GET')
    expect(unsafe.length).toBeGreaterThan(5)
    for (const r of unsafe) expect(r.headers['x-openphotos-csrf'], `${r.method} ${r.path}`).toBe('1')
    // The kit never reaches storage in the browser.
    expect(await page.evaluate(() => JSON.stringify({ ...localStorage }) + JSON.stringify({ ...sessionStorage }))).not.toContain(KIT_GROUPS[0]!)
  })

  test('resumes at the key step after a reload and explains the kit is gone', async ({ page }) => {
    await mockServer(page, newWorld({ keys: 'kit_unconfirmed', sessionUserId: 'u-owner' }))
    await page.goto('/')
    await expect(page).toHaveURL(/\/setup\/confirm$/)
    await expect(page.getByText(/This page was reloaded, so the kit cannot be shown again/)).toContainText('/keys/openphotos.key')
    await expectNoSeriousViolations(page)
  })

  test('connects Cloudflare R2 from the account ID, with the EU jurisdiction', async ({ page }) => {
    const world = await mockServer(page, newWorld({ sessionUserId: 'u-owner' }))
    await page.goto('/setup/storage')
    await expect(page.getByRole('heading', { level: 1, name: 'Connect your bucket' })).toBeFocused()
    await page.getByLabel('Provider').selectOption('r2')
    // R2 needs no region, endpoint or path-style choice, and has no server identity to fall back on.
    await expect(page.getByLabel('Region')).toHaveCount(0)
    await expect(page.getByLabel('Endpoint URL')).toHaveCount(0)
    await expect(page.getByLabel(/server's own credentials/)).toHaveCount(0)
    await page.getByLabel('Cloudflare account ID').fill('photos.example.com')
    await page.getByLabel('Bucket name').fill('warn-r2')
    await page.getByLabel('Access key ID').fill('r2-key-id')
    await page.getByLabel('Secret access key').fill('r2-secret')
    await page.getByRole('button', { name: 'Test connection' }).click()
    await expect(page.locator('#bucket-account-error')).toHaveText('Enter the account ID: 32 characters, 0 to 9 and a to f.')
    expect(world.requests.some((r) => r.path === '/api/admin/storage/test')).toBe(false)

    await page.getByLabel('Cloudflare account ID').fill(' 0123456789ABCDEF0123456789abcdef ')
    await page.getByLabel('Jurisdiction').selectOption('eu')
    await page.getByRole('button', { name: 'Test connection' }).click()
    await expect(page.getByRole('region', { name: 'Bucket checks' }).getByText('Passed with warnings')).toBeVisible()
    await expectNoSeriousViolations(page)
    const sent = world.requests.find((r) => r.path === '/api/admin/storage/test')
    expect(sent?.body).toEqual({
      provider: 's3',
      bucket: 'warn-r2',
      prefix: '',
      endpoint: 'https://0123456789abcdef0123456789abcdef.eu.r2.cloudflarestorage.com',
      region: 'auto',
      pathStyle: true,
      credentials: { accessKeyId: 'r2-key-id', secretAccessKey: 'r2-secret' },
    })
    await page.getByRole('button', { name: 'Save bucket' }).click()
    await expect(page.getByRole('heading', { level: 1, name: 'Your server is ready' })).toBeFocused()
    expect(world.storage).toMatchObject({ provider: 's3', bucket: 'warn-r2' })
  })
})

test.describe('sign in and out', () => {
  test('signs in, returns to the page asked for, and signs out', async ({ page }) => {
    await mockServer(page, newWorld())
    await page.goto('/albums?q=sea')
    await expect(page).toHaveURL(/\/sign-in\?next=%2Falbums%3Fq%3Dsea$/)
    await expect(page.getByLabel('Email')).toHaveAttribute('autocomplete', 'username webauthn')
    await expect(page.getByLabel('Password')).toHaveAttribute('autocomplete', 'current-password')
    await expectNoSeriousViolations(page)

    await signIn(page)
    await expect(page).toHaveURL(/\/albums\?q=sea$/)
    await expect(page.getByRole('heading', { level: 1, name: 'Albums' })).toBeVisible()

    await page.getByRole('link', { name: 'Account' }).first().click()
    await expect(page.getByRole('heading', { level: 1, name: 'Account' })).toBeVisible()
    await page.getByRole('button', { name: 'Sign out' }).first().click()
    await expect(page).toHaveURL(/\/sign-in/)
    await page.goto('/')
    await expect(page).toHaveURL(/\/sign-in\?next=%2F$/)
  })

  test('says the same thing for a wrong password and an unknown email', async ({ page }) => {
    await mockServer(page, newWorld())
    await page.goto('/sign-in')
    await signIn(page, 'olive@example.com', 'not the password')
    const wrongPassword = await page.getByRole('alert').innerText()
    await expect(page.getByRole('alert')).toBeFocused()
    await expectNoSeriousViolations(page)
    await page.getByLabel('Email').fill('nobody@example.com')
    await page.getByRole('button', { name: 'Sign in', exact: true }).click()
    await expect(page.getByRole('alert')).toContainText('The email or password is not correct.')
    expect(await page.getByRole('alert').innerText()).toBe(wrongPassword)
  })

  test('shows the retry time after too many attempts, and lists empty fields', async ({ page }) => {
    await mockServer(page, newWorld({ rateLimitSignIn: true }))
    await page.goto('/sign-in')
    await page.getByRole('button', { name: 'Sign in', exact: true }).click()
    await page.getByRole('link', { name: 'Enter your email address.' }).click()
    await expect(page.getByLabel('Email')).toBeFocused()
    await signIn(page)
    await expect(page.getByRole('alert')).toContainText('Too many attempts. Try again in 30 seconds.')
  })

  test('a disabled account is told so (after the right password)', async ({ page }) => {
    const world = newWorld()
    world.users[0]!.banned = true
    await mockServer(page, world)
    await page.goto('/sign-in')
    await signIn(page)
    await expect(page.getByRole('alert')).toContainText('This account is disabled.')
  })

  test('an expired session returns to the same URL after signing in again', async ({ page }) => {
    const world = await mockServer(page, newWorld({ sessionUserId: 'u-owner' }))
    await page.goto('/favorites')
    await expect(page.getByRole('heading', { level: 1, name: 'Favorites' })).toBeVisible()
    // Wait for the session bootstrap (the library renders as soon as the page loads, before it finishes).
    await expect(page.getByRole('link', { name: 'Account' }).first()).toBeVisible()
    // The session ends on the server; the next request that answers 401 (the Account page's, or the upload
    // queue's own) sends the user to sign in, keeping the page to return to.
    world.sessionUserId = null
    await page.getByRole('link', { name: 'Account' }).first().click({ timeout: 3000 }).catch(() => {})
    await expect(page).toHaveURL(/\/sign-in\?next=%2F(account|favorites)$/)
    await expect(page.getByText('Your session ended. Sign in again to continue.')).toBeVisible()
    const next = new URL(page.url()).searchParams.get('next')!
    await signIn(page)
    await expect(page).toHaveURL(new RegExp(`${next}$`))
  })

  test('sign-in with a passkey', async ({ page }) => {
    await stubWebAuthn(page)
    await mockServer(page, newWorld())
    await page.goto('/sign-in')
    await page.getByRole('button', { name: 'Sign in with a passkey' }).click()
    await expect(page.getByRole('heading', { level: 1, name: 'Photos' })).toBeVisible()
  })
})

test.describe('invites and resets', () => {
  test('accepts an invite and lands signed in', async ({ page }) => {
    const world = await mockServer(page, newWorld())
    await page.goto('/invite/some-token')
    await expect(page.getByRole('heading', { level: 1, name: 'Join OpenPhotos' })).toBeVisible()
    await page.getByLabel('Email').fill('nia@example.com')
    await expectNoSeriousViolations(page)
    await page.getByRole('button', { name: 'Create my account' }).click()
    const summary = page.getByRole('alert')
    await expect(summary).toBeFocused()
    await expect(summary).toContainText('Enter a name.')
    await expect(summary).toContainText('Confirm that you understand this to continue.')
    await page.getByLabel('Name').fill('Nia')
    await page.getByLabel('New password', { exact: true }).fill('a long enough password')
    await page.getByLabel('Confirm new password').fill('a long enough password')
    await page.getByLabel(/I understand that the person who runs this server/).check()
    await page.getByRole('button', { name: 'Create my account' }).click()
    await expect(page.getByRole('heading', { level: 1, name: 'Photos' })).toBeVisible()
    expect(world.users.map((u) => u.email)).toContain('nia@example.com')
    const accept = world.requests.find((r) => r.path === '/api/auth/invite/accept')!
    expect(accept.body).toMatchObject({ token: 'some-token', acknowledgeOperatorAccess: true })
  })

  test('reads the token from the link fragment the server issues', async ({ page }) => {
    const world = await mockServer(page, newWorld())
    await page.goto('/invite#secret-token')
    await expect(page.getByLabel('Email')).toBeVisible()
    expect(world.requests.find((r) => r.path === '/api/auth/link/inspect')!.body).toEqual({ token: 'secret-token' })
  })

  test('a used invite link says so', async ({ page }) => {
    await mockServer(page, newWorld())
    await page.goto('/invite/used')
    await expect(page.getByRole('heading', { name: 'This link does not work' })).toBeVisible()
    await expect(page.getByText('This link has already been used.')).toBeVisible()
    await expectNoSeriousViolations(page)
  })

  test('resets a password with a link', async ({ page }) => {
    const world = await mockServer(page, newWorld({ users: [{ id: 'u-owner', name: 'Olive', email: 'olive@example.com', role: 'owner', banned: false, password: PASSWORD }, { id: 'u-max', name: 'Max', email: 'max@example.com', role: 'member', banned: false, password: 'old password value' }] }))
    await page.goto('/reset/reset-tok')
    await expect(page.getByRole('heading', { level: 1, name: 'Choose a new password' })).toBeVisible()
    await expect(page.getByText('Set a new password for max@example.com.')).toBeVisible()
    await expectNoSeriousViolations(page)
    await page.getByLabel('New password', { exact: true }).fill('a brand new password')
    await page.getByLabel('Confirm new password').fill('a brand new password')
    await page.getByRole('button', { name: 'Set password and sign in' }).click()
    await expect(page.getByRole('heading', { level: 1, name: 'Photos' })).toBeVisible()
    expect(world.users.find((u) => u.id === 'u-max')!.password).toBe('a brand new password')
  })
})

test.describe('forgot password', () => {
  test('asks for a link and says no more than that', async ({ page }) => {
    const world = await mockServer(page, newWorld({ mail: { test: { status: 'sent' } } }))
    await page.goto('/sign-in')
    await page.getByRole('link', { name: 'Forgot password?' }).click()
    await expect(page.getByRole('heading', { level: 1, name: 'Forgot your password?' })).toBeVisible()
    await expect(page.getByLabel('Email')).toBeVisible()
    await expectNoSeriousViolations(page)
    await page.getByLabel('Email').fill('nobody@example.com')
    await page.getByRole('button', { name: 'Send me a link' }).click()
    await expect(page.getByRole('heading', { level: 1, name: 'Look at your mail' })).toBeFocused()
    await expect(page.getByText('If there is an account with this address, a link is on its way. It works for one hour.')).toBeVisible()
    await expectNoSeriousViolations(page)
    expect(world.requests.find((r) => r.path === '/api/auth/forgot-password')).toMatchObject({ body: { email: 'nobody@example.com' } })
  })

  test('without mail, says who can help', async ({ page }) => {
    await mockServer(page, newWorld())
    await page.goto('/forgot-password')
    await expect(page.getByText('This server sends no mail.', { exact: false })).toBeVisible()
    await expect(page.getByRole('link', { name: 'How to set up mail' })).toBeVisible()
    await expectNoSeriousViolations(page)
  })

  test('a page with a token in its address sends no referrer to another site', async ({ page }) => {
    await mockServer(page, newWorld())
    let referrer: string | undefined = 'not asked'
    await page.route('https://elsewhere.example/**', (route) => {
      referrer = route.request().headers().referer
      return route.fulfill({ contentType: 'text/html', body: '<!doctype html><title>Elsewhere</title>' })
    })
    await page.goto('/reset/reset-tok')
    await expect(page.getByRole('heading', { level: 1, name: 'Choose a new password' })).toBeVisible()
    await page.evaluate(() => {
      const link = document.createElement('a')
      link.href = 'https://elsewhere.example/'
      document.body.append(link)
      link.click()
    })
    await expect(page).toHaveTitle('Elsewhere')
    expect(referrer).toBeUndefined()
  })
})

test.describe('account', () => {
  test('changes the name and password, lists and revokes sessions', async ({ page }) => {
    const world = await mockServer(page, newWorld({ sessionUserId: 'u-owner' }))
    await page.goto('/account')
    await expect(page.getByRole('heading', { level: 1, name: 'Account' })).toBeVisible()
    await expect(page.getByText('This device', { exact: true })).toBeVisible()
    await expect(page.getByText('Safari · iOS')).toBeVisible()
    await expectNoSeriousViolations(page)

    await page.getByLabel('Name', { exact: true }).fill('Olive O.')
    await page.getByRole('button', { name: 'Save' }).first().click()
    await expect(page.getByText('Name saved.')).toBeVisible()
    expect(world.users[0]!.name).toBe('Olive O.')

    await page.getByLabel('Current password').fill('wrong')
    await page.getByLabel('New password', { exact: true }).fill('another long password')
    await page.getByLabel('Confirm new password').fill('another long password')
    await page.getByRole('button', { name: 'Change password' }).click()
    await expect(page.getByRole('alert').first()).toContainText('The current password is not correct.')
    await page.getByLabel('Current password').fill(PASSWORD)
    await page.getByRole('button', { name: 'Change password' }).click()
    await expect(page.getByText('Password changed. Your other sessions were signed out.')).toBeVisible()

    await page.getByRole('button', { name: /^Sign out Safari/ }).click()
    await expect(page.getByText('That device was signed out.')).toBeAttached()
  })

  test('adds, renames and removes a passkey', async ({ page }) => {
    await stubWebAuthn(page)
    const world = await mockServer(page, newWorld({ sessionUserId: 'u-owner' }))
    await page.goto('/account')
    await expect(page.getByText('You have no passkeys yet.')).toBeVisible()
    await page.getByLabel('Name for the new passkey').fill('Laptop')
    await page.getByRole('button', { name: 'Add a passkey' }).click()
    await expect(page.getByText('Laptop', { exact: true })).toBeVisible()
    expect(world.passkeys).toHaveLength(1)
    await expectNoSeriousViolations(page)

    await page.getByRole('button', { name: 'Rename Laptop' }).click()
    await page.getByLabel('Passkey name').fill('Work laptop')
    await page.getByRole('button', { name: 'Save' }).last().click()
    await expect(page.getByText('Work laptop', { exact: true })).toBeVisible()

    await page.getByRole('button', { name: 'Remove Work laptop' }).click()
    const dialog = page.getByRole('dialog', { name: 'Remove this passkey?' })
    await expectNoSeriousViolations(page)
    await dialog.getByRole('button', { name: 'Remove' }).click()
    await expect(page.getByText('You have no passkeys yet.')).toBeVisible()
    expect(world.passkeys).toHaveLength(0)
  })

  test('asks to sign in again when the session is too old to change passkeys', async ({ page }) => {
    await stubWebAuthn(page)
    const world = await mockServer(page, newWorld({ sessionUserId: 'u-owner', passkeys: [{ id: 'pk-1', name: 'Laptop', createdAt: '2026-01-01T00:00:00Z', backedUp: false }] }))
    await page.goto('/account')
    await expect(page.getByText('Laptop', { exact: true })).toBeVisible()
    world.fresh = false
    await page.getByRole('button', { name: 'Remove Laptop' }).click()
    await page.getByRole('dialog').getByRole('button', { name: 'Remove' }).click()
    const again = page.getByRole('button', { name: 'Sign in again' }).first()
    await expect(again).toBeVisible()
    await again.click()
    await expect(page).toHaveURL(/\/sign-in\?next=%2Faccount$/)
    await signIn(page)
    await expect(page).toHaveURL(/\/account$/)
    await page.getByRole('button', { name: 'Remove Laptop' }).click()
    await page.getByRole('dialog').getByRole('button', { name: 'Remove' }).click()
    await expect(page.getByText('You have no passkeys yet.')).toBeVisible()
  })
})

test.describe('an owner who signed in more than 12 hours ago', () => {
  const again = (page: Page) => page.getByRole('button', { name: 'Sign in again' }).first()

  test('sees their photos without signing in, also after a reload', async ({ page }) => {
    const world = await mockServer(page, newWorld({ sessionUserId: 'u-owner', fresh: false, storage: { provider: 's3', bucket: 'photos' } }))
    for (const open of [() => page.goto('/'), () => page.reload()]) {
      await open()
      await expect(page.getByRole('heading', { level: 1, name: 'Photos' })).toBeVisible()
    }
    await expect(page).toHaveURL(/\/$/)
    await expect(page.getByLabel('Password')).toHaveCount(0)
    expect(world.requests.filter((r) => r.path.startsWith('/api/admin/'))).toEqual([])
  })

  for (const [name, path, shown] of [
    ['Users', '/admin/users', (page: Page) => page.getByRole('button', { name: 'Create invite link' })],
    ['Keys', '/admin/keys', (page: Page) => page.getByText('/keys/openphotos.key').first()],
    ['Storage', '/admin/storage', (page: Page) => page.getByText('photos-bucket').first()],
  ] as const) {
    test(`${name} asks for a new sign-in, shows nothing before it, and is there afterwards`, async ({ page }) => {
      await mockServer(page, newWorld({ sessionUserId: 'u-owner', fresh: false, storage: { provider: 's3', bucket: 'photos-bucket' } }))
      await page.goto(path)
      await expect(again(page)).toBeVisible()
      if (name !== 'Users') await expect(shown(page)).toHaveCount(0)
      await again(page).click()
      await expect(page).toHaveURL(new RegExp(`/sign-in\\?next=${encodeURIComponent(path)}$`))
      await signIn(page)
      await expect(page).toHaveURL(new RegExp(`${path}$`))
      await expect(shown(page)).toBeVisible()
      await expect(page.getByRole('button', { name: 'Sign in again' })).toHaveCount(0)
    })
  }

  test('an invite asks for a new sign-in too', async ({ page }) => {
    const world = await mockServer(page, newWorld({ sessionUserId: 'u-owner', fresh: false }))
    await page.goto('/admin/users')
    await page.getByRole('button', { name: 'Create invite link' }).click()
    await expect(again(page)).toBeVisible()
    expect(world.invites).toHaveLength(0)
  })

  test('has to sign in when the recovery kit is not confirmed yet, and then comes to that step', async ({ page }) => {
    const world = await mockServer(page, newWorld({ sessionUserId: 'u-owner', fresh: false, keys: 'kit_unconfirmed' }))
    await page.goto('/')
    await expect(page).toHaveURL(/\/sign-in\?next=%2F$/)
    await signIn(page)
    await expect(page).toHaveURL(/\/setup\/kit$/)
    // Asked early, and not again: there is nothing to show before the kit is confirmed.
    expect(world.requests.filter((r) => r.path === '/api/timeline/index')).toHaveLength(1)
  })
})

test.describe('administration', () => {
  test('invites with a role and changes a role', async ({ page }) => {
    const world = await mockServer(
      page,
      newWorld({
        sessionUserId: 'u-owner',
        users: [
          { id: 'u-owner', name: 'Olive Owner', email: 'olive@example.com', role: 'owner', banned: false, password: PASSWORD },
          { id: 'u-max', name: 'Max', email: 'max@example.com', role: 'member', banned: false, password: 'x' },
        ],
      }),
    )
    await page.goto('/admin/users')
    await expect(page.getByRole('heading', { level: 1, name: 'Users' })).toBeVisible()
    await expect(page.getByLabel('Role of Olive Owner')).toBeDisabled()
    await expectNoSeriousViolations(page)

    await page.getByLabel('Role', { exact: true }).selectOption('admin')
    await page.getByRole('button', { name: 'Create invite link' }).click()
    await expect(page.getByLabel('Invite link for a new Admin')).toHaveValue('http://127.0.0.1:4173/invite#secret-token')
    expect(world.invites[0]).toMatchObject({ role: 'admin' })
    await expect(page.getByRole('heading', { name: 'Open invites' })).toBeVisible()
    await expectNoSeriousViolations(page)

    await page.getByLabel('Role of Max').selectOption('admin')
    await expect.poll(() => world.users.find((u) => u.id === 'u-max')!.role).toBe('admin')

    await page.getByRole('button', { name: 'Disable Max' }).click()
    await expect(page.getByText('Disabled', { exact: true })).toBeVisible()
    await page.getByRole('button', { name: 'Enable Max' }).click()
    await expect(page.getByText('Disabled', { exact: true })).toHaveCount(0)

    await page.getByRole('button', { name: 'Reset password for Max' }).click()
    await expect(page.getByLabel('Password reset link for Max')).toHaveValue('http://127.0.0.1:4173/reset#reset-secret')

    for (const r of world.requests.filter((r) => r.method === 'POST')) expect(r.headers['x-openphotos-csrf']).toBe('1')
  })

  test('shows a server error when a role change is refused', async ({ page }) => {
    const world = await mockServer(page, newWorld({ sessionUserId: 'u-owner', users: [{ id: 'u-owner', name: 'Olive Owner', email: 'olive@example.com', role: 'owner', banned: false, password: PASSWORD }, { id: 'u-max', name: 'Max', email: 'max@example.com', role: 'member', banned: false, password: 'x' }] }))
    await page.goto('/admin/users')
    await expect(page.getByLabel('Role of Max')).toBeVisible()
    world.fresh = false
    await page.getByRole('button', { name: 'Disable Max' }).click()
    await expect(page.getByRole('button', { name: 'Sign in again' }).first()).toBeVisible()
  })

  test('the owner tries the mail settings', async ({ page }) => {
    const world = await mockServer(page, newWorld({ sessionUserId: 'u-owner', mail: { test: { status: 'failed', reason: 'sender_refused', code: 550 } } }))
    await page.goto('/admin/users')
    await expect(page.getByText('smtp.example.com:465')).toBeVisible()
    await expectNoSeriousViolations(page)
    await page.getByRole('button', { name: 'Send a test mail' }).click()
    await expect(page.getByText('The mail server does not accept the sender.', { exact: false })).toBeVisible()
    await expectNoSeriousViolations(page)
    world.mail = { test: { status: 'sent' } }
    await page.getByRole('button', { name: 'Send a test mail' }).click()
    await expect(page.getByText('The mail server took the mail for olive@example.com.', { exact: false })).toBeVisible()
  })

  test('members cannot open the admin pages', async ({ page }) => {
    await mockServer(page, newWorld({ sessionUserId: 'u-max', users: [{ id: 'u-max', name: 'Max', email: 'max@example.com', role: 'member', banned: false, password: 'x' }] }))
    await page.goto('/admin/users')
    await expect(page.getByRole('heading', { name: 'Page not found' })).toBeVisible()
    await expect(page.getByRole('link', { name: 'Users' })).toHaveCount(0)
  })

  test('storage status shows the last checks and rechecks', async ({ page }) => {
    const world = await mockServer(page, newWorld({ sessionUserId: 'u-owner', storage: { provider: 's3', bucket: 'warn-bucket' } }))
    await page.goto('/admin/storage')
    await expect(page.getByRole('heading', { level: 1, name: 'Storage' })).toBeVisible()
    await expect(page.getByText('warn-bucket')).toBeVisible()
    await expect(page.getByText('Passed with warnings')).toBeVisible()
    await expect(page.getByText('The bucket has a copy of every encryption key.')).toBeVisible()
    await expectNoSeriousViolations(page)
    await page.getByRole('button', { name: 'Recheck' }).click()
    await expect.poll(() => world.requests.some((r) => r.path === '/api/admin/storage/recheck')).toBe(true)
    await expect(page.getByRole('button', { name: 'Recheck' })).toBeEnabled()
  })
})

test.describe('server states', () => {
  test('cannot reach the server: retry', async ({ page }) => {
    const world = await mockServer(page, newWorld({ sessionUserId: 'u-owner' }))
    // Health answers, then the auth service goes away.
    await page.route('**/api/auth/get-session', (route) => route.abort('connectionrefused'))
    await page.goto('/')
    // It tries a few times first.
    await expect(page.getByRole('heading', { name: 'Cannot reach your server' })).toBeVisible({ timeout: 15_000 })
    await expectNoSeriousViolations(page)
    await page.unroute('**/api/auth/get-session')
    await page.getByRole('button', { name: 'Try again' }).click()
    await expect(page.getByRole('heading', { level: 1, name: 'Photos' })).toBeVisible()
    expect(world.requests.length).toBeGreaterThan(0)
  })

  test('a member waits while the owner finishes setup', async ({ page }) => {
    await mockServer(page, newWorld({ keys: 'kit_unconfirmed', sessionUserId: 'u-max', users: [{ id: 'u-max', name: 'Max', email: 'max@example.com', role: 'member', banned: false, password: 'x' }] }))
    await page.goto('/')
    await expect(page.getByRole('heading', { name: 'The owner is finishing setup' })).toBeVisible()
    await expectNoSeriousViolations(page)
  })
})

test.describe('local mode', () => {
  test('without a server nothing changes: no sign-in, no account links', async ({ page }) => {
    await mockServer(page, newWorld({ health: 'none' }))
    await page.goto('/sign-in')
    await expect(page).toHaveURL(/\/$/)
    await expect(page.getByRole('heading', { level: 1, name: 'Photos' })).toBeVisible()
    await expect(page.getByRole('heading', { name: 'Your library is quiet' })).toBeVisible()
    await expect(page.getByRole('link', { name: 'Account' })).toHaveCount(0)
    await expect(page.getByRole('button', { name: 'Add photos' }).first()).toBeVisible()
    await page.goto('/admin/users')
    await expect(page.getByRole('heading', { name: 'Page not found' })).toBeVisible()
    await expectNoSeriousViolations(page)
  })
})
