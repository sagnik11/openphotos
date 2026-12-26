import type { Page, Route } from '@playwright/test'

/**
 * A mock OpenPhotos server for the browser: `/api/health`, the auth service (`/api/auth/*`, auth/README.md) and the
 * FastAPI routes the sign-in, setup and admin screens use (`/api/me`, `/api/admin/keys`, `/api/admin/storage`,
 * `/api/uploads`). State lives in `World`, so a test can set the scene (a fresh server, a signed-in owner) and read
 * what the client sent. The real thing is covered by the CI integration job.
 */

export type MockUser = { id: string; name: string; email: string; role: 'owner' | 'admin' | 'member'; banned: boolean; password: string }
export type Request = { method: string; path: string; body: unknown; headers: Record<string, string> }

export const KIT_GROUPS = ['ABCDE', 'FGHJK', 'LMNPQ', 'RSTUV', 'WXYZ2', '34567', 'ABCD2', 'EFGH3', 'JKLM4', 'NPQR5', 'STUV6', 'WXYZ7']
export const KIT = `OPK1-${KIT_GROUPS.join('-')}`

export type World = {
  health: 'ok' | 'down' | 'none'
  needsSetup: boolean
  setupToken: string
  users: MockUser[]
  sessionUserId: string | null
  /** Sessions older than this are refused on fresh-session routes. */
  fresh: boolean
  keys: 'setup_required' | 'kit_unconfirmed' | 'ready'
  challenge: [number, number]
  storage: null | { provider: string; bucket: string }
  passkeys: { id: string; name: string; createdAt: string; backedUp: boolean }[]
  invites: { id: string; role: string; expiresAt: string }[]
  /** Fail the next sign-in with this status (401 default behaviour is by password). */
  rateLimitSignIn: boolean
  /** The mail server, if there is one, and what becomes of a test mail. */
  mail: null | { test: { status: 'sent' } | { status: 'failed'; reason: string; code: number | null } }
  requests: Request[]
}

export function newWorld(overrides: Partial<World> = {}): World {
  return {
    health: 'ok',
    needsSetup: false,
    setupToken: 'SETUP-TOKEN-1234',
    users: [{ id: 'u-owner', name: 'Olive Owner', email: 'olive@example.com', role: 'owner', banned: false, password: 'correct horse battery' }],
    sessionUserId: null,
    fresh: true,
    keys: 'ready',
    challenge: [3, 8],
    storage: null,
    mail: null,
    passkeys: [],
    invites: [],
    rateLimitSignIn: false,
    requests: [],
    ...overrides,
  }
}

const json = (route: Route, status: number, body: unknown, headers: Record<string, string> = {}) =>
  route.fulfill({ status, contentType: 'application/json', headers: { 'cache-control': 'no-store', ...headers }, body: JSON.stringify(body) }).catch(() => {})

const authError = (route: Route, status: number, code: string, message: string, headers: Record<string, string> = {}) =>
  json(route, status, { code, message }, headers)
const apiError = (route: Route, status: number, code: string, message: string, extra: object = {}) =>
  json(route, status, { detail: { code, message, ...extra } })

export function checkReport(bucket: string) {
  const bad = bucket.startsWith('bad')
  const warn = bad || bucket.startsWith('warn')
  const results = [
    { id: 'connectivity', title: 'Connectivity', status: 'ok', message: 'Reached the bucket and wrote a probe object.', remediation: null },
    { id: 'write', title: 'Write and read back', status: 'ok', message: 'The object read back byte for byte.', remediation: null },
    {
      id: 'public_access',
      title: 'Public access',
      status: bad ? 'fail' : 'unknown',
      message: bad ? 'Anyone on the internet can read objects in this bucket.' : 'This key cannot inspect the public access settings.',
      remediation: bad ? 'Turn on Block Public Access for the bucket, then test again.' : 'Grant s3:GetBucketPublicAccessBlock, or confirm the setting by hand.',
    },
    {
      id: 'versioning',
      title: 'Versioning',
      status: warn ? 'warn' : 'ok',
      message: warn ? 'Versioning is on: deleted photos stay in the bucket and are billed.' : 'Versioning is off.',
      remediation: warn ? 'Add a rule that expires noncurrent versions after a few days.' : null,
    },
  ]
  return {
    provider: 's3',
    bucket,
    checkedAt: '2026-12-21T10:00:00Z',
    canSave: !bad,
    overall: bad ? 'fail' : warn ? 'warn' : 'unknown',
    counts: { ok: 2, warn: warn ? 1 : 0, fail: bad ? 1 : 0, unknown: bad ? 0 : 1 },
    results,
  }
}

const sessionBody = (user: MockUser, fresh = true) => ({
  session: { id: 'sess-current', token: 'tok-current', userId: user.id, createdAt: new Date(Date.now() - (fresh ? 0 : 13 * 3_600_000)).toISOString(), expiresAt: '2027-01-01T00:00:00Z', userAgent: 'Playwright', ipAddress: '127.0.0.1' },
  user: { id: user.id, email: user.email, name: user.name, role: user.role, banned: user.banned },
})
const meBody = (user: MockUser) => ({ id: user.id, email: user.email, displayName: user.name, role: user.role, libraryId: 'lib-1', createdAt: '2026-01-01T00:00:00Z' })

export async function mockServer(page: Page, world: World): Promise<World> {
  await page.route('**/api/**', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const path = url.pathname
    const method = request.method()
    let body: unknown = null
    try {
      body = request.postDataJSON()
    } catch {
      body = null
    }
    world.requests.push({ method, path, body, headers: request.headers() })
    const unsafe = method !== 'GET' && method !== 'HEAD'
    const user = world.users.find((u) => u.id === world.sessionUserId) ?? null
    const b = (body ?? {}) as Record<string, string>

    // The server enforces the CSRF header on every unsafe request; so does the mock.
    if (unsafe && request.headers()['x-openphotos-csrf'] !== '1') return authError(route, 403, 'CSRF_FAILED', 'Missing the X-OpenPhotos-CSRF header.')

    if (path === '/api/health') {
      if (world.health === 'down') return route.abort('connectionrefused')
      if (world.health === 'none') return route.fulfill({ status: 200, contentType: 'text/html', body: '<!doctype html>' })
      return json(route, 200, { status: 'ok', version: 'test' })
    }

    // ---- auth service ----
    if (path === '/api/auth/setup/status') return json(route, 200, { needsSetup: world.needsSetup, setupTokenRequired: true, mail: world.mail !== null })
    if (path === '/api/auth/setup' && method === 'POST') {
      if (!world.needsSetup) return authError(route, 409, 'SETUP_COMPLETE', 'This server is already set up.')
      if (b.setupToken !== world.setupToken) return authError(route, 403, 'INVALID_SETUP_TOKEN', 'The setup token is not correct.')
      const owner: MockUser = { id: 'u-owner', name: b.name!, email: b.email!, role: 'owner', banned: false, password: b.password! }
      world.users = [owner]
      world.needsSetup = false
      world.sessionUserId = owner.id
      world.keys = 'setup_required'
      return json(route, 201, { user: meBody(owner) })
    }
    if (path === '/api/auth/get-session') return json(route, 200, user ? sessionBody(user, world.fresh) : null)
    if (path === '/api/auth/sign-in/email') {
      if (world.rateLimitSignIn) return authError(route, 429, 'RATE_LIMIT', 'Too many requests', { 'X-Retry-After': '30' })
      const found = world.users.find((u) => u.email === b.email)
      if (!found || found.password !== b.password) return authError(route, 401, 'INVALID_EMAIL_OR_PASSWORD', 'Invalid email or password')
      if (found.banned) return authError(route, 403, 'BANNED_USER', 'You have been banned from this application.')
      world.sessionUserId = found.id
      world.fresh = true
      return json(route, 200, { redirect: false, token: 'tok', user: { id: found.id, email: found.email, name: found.name } })
    }
    if (path === '/api/auth/sign-out') {
      world.sessionUserId = null
      return json(route, 200, { success: true })
    }
    if (path === '/api/auth/list-sessions') {
      if (!user) return authError(route, 401, 'UNAUTHORIZED', 'Sign in to continue.')
      if (!world.fresh) return authError(route, 403, 'SESSION_NOT_FRESH', 'Sign in again to continue.')
      return json(route, 200, [
        { id: 'sess-current', token: 'tok-current', userAgent: 'Mozilla/5.0 (X11; Linux x86_64) Chrome/120', ipAddress: '127.0.0.1', createdAt: new Date().toISOString() },
        { id: 'sess-phone', token: 'tok-phone', userAgent: 'Mozilla/5.0 (iPhone) Safari/605', ipAddress: '10.0.0.4', createdAt: '2026-12-01T10:00:00Z' },
      ])
    }
    if (path === '/api/auth/revoke-session' || path === '/api/auth/revoke-other-sessions') return json(route, 200, { status: true })
    if (path === '/api/auth/update-user') {
      if (user) user.name = b.name!
      return json(route, 200, { status: true })
    }
    if (path === '/api/auth/change-password') {
      if (!user || user.password !== b.currentPassword) return authError(route, 400, 'INVALID_PASSWORD', 'Invalid password')
      user.password = b.newPassword!
      return json(route, 200, { token: null, user: { id: user.id } })
    }
    if (path === '/api/auth/link/inspect') {
      if (b.token === 'used') return authError(route, 410, 'LINK_USED', 'This link has already been used.')
      if (b.token === 'reset-tok') return json(route, 200, { purpose: 'reset', role: 'member', expiresAt: '2027-01-01T00:00:00Z', email: 'max@example.com', name: 'Max' })
      return json(route, 200, { purpose: 'invite', role: 'member', expiresAt: '2027-01-01T00:00:00Z', email: null, name: null, invitedBy: 'Olive Owner' })
    }
    if (path === '/api/auth/invite/accept') {
      if (!b.acknowledgeOperatorAccess) return authError(route, 400, 'ACKNOWLEDGEMENT_REQUIRED', 'Confirm.')
      const created: MockUser = { id: 'u-new', name: b.name!, email: b.email!, role: 'member', banned: false, password: b.password! }
      world.users.push(created)
      world.sessionUserId = created.id
      return json(route, 201, { user: meBody(created) })
    }
    if (path === '/api/auth/forgot-password') {
      if (!world.mail) return authError(route, 409, 'MAIL_OFF', 'This server sends no mail.')
      return json(route, 200, { status: true })
    }
    if (path === '/api/auth/link/reset-password') {
      const target = world.users.find((u) => u.email === 'max@example.com')
      if (target) {
        target.password = b.newPassword!
        world.sessionUserId = target.id
      }
      return json(route, 200, { user: target ? meBody(target) : {} })
    }

    // ---- admin: users (owner, fresh session) ----
    if (path.startsWith('/api/auth/admin/') || path.startsWith('/api/auth/invite/')) {
      if (!user) return authError(route, 401, 'UNAUTHORIZED', 'Sign in to continue.')
      if (!world.fresh) return authError(route, 403, 'SESSION_NOT_FRESH', 'Sign in again to continue.')
      if (path === '/api/auth/admin/list-users') return json(route, 200, { users: world.users.map(({ password: _p, ...u }) => u), total: world.users.length })
      if (path === '/api/auth/invite/list') return json(route, 200, world.invites.map((i) => ({ ...i, purpose: 'invite', userId: null, createdBy: user.id, createdAt: '2026-12-21T00:00:00Z' })))
      if (path === '/api/auth/invite/create') {
        const invite = { id: `inv-${world.invites.length + 1}`, role: b.role ?? 'member', expiresAt: '2027-01-01T00:00:00Z' }
        world.invites.push(invite)
        return json(route, 201, { ...invite, purpose: 'invite', token: 'secret-token', link: 'http://127.0.0.1:4173/invite#secret-token' })
      }
      if (path === '/api/auth/invite/revoke') {
        world.invites = world.invites.filter((i) => i.id !== b.id)
        return json(route, 200, { status: true })
      }
      const target = world.users.find((u) => u.id === b.userId)
      if (b.userId === user.id) return authError(route, 400, 'CANNOT_CHANGE_SELF', 'You cannot do this to your own account here.')
      if (!target) return authError(route, 404, 'USER_NOT_FOUND', 'No such user.')
      if (path === '/api/auth/admin/set-role') target.role = b.role as MockUser['role']
      if (path === '/api/auth/admin/ban-user') target.banned = true
      if (path === '/api/auth/admin/unban-user') target.banned = false
      if (path === '/api/auth/admin/create-reset-link') return json(route, 201, { id: 'r1', purpose: 'reset', role: target.role, token: 'reset-secret', link: 'http://127.0.0.1:4173/reset#reset-secret', expiresAt: '2027-01-01T00:00:00Z' })
      return json(route, 200, { user: { id: target.id, role: target.role, banned: target.banned } })
    }

    // ---- passkeys ----
    if (path.startsWith('/api/auth/passkey/')) {
      if (path === '/api/auth/passkey/generate-authenticate-options') {
        return json(route, 200, { challenge: 'Y2hhbGxlbmdl', rpId: '127.0.0.1', timeout: 60000, userVerification: 'required', allowCredentials: [] })
      }
      if (path === '/api/auth/passkey/verify-authentication') {
        const owner = world.users[0]!
        world.sessionUserId = owner.id
        return json(route, 200, { session: sessionBody(owner).session, user: sessionBody(owner).user })
      }
      if (!user) return authError(route, 401, 'UNAUTHORIZED', 'Sign in to continue.')
      if (path === '/api/auth/passkey/list-user-passkeys') return json(route, 200, world.passkeys)
      if (path === '/api/auth/passkey/generate-register-options') {
        if (!world.fresh) return authError(route, 403, 'SESSION_NOT_FRESH', 'Sign in again to continue.')
        return json(route, 200, {
          challenge: 'Y2hhbGxlbmdl',
          rp: { name: 'OpenPhotos', id: '127.0.0.1' },
          user: { id: 'dXNlcg', name: user.email, displayName: user.name },
          pubKeyCredParams: [{ type: 'public-key', alg: -7 }],
          timeout: 60000,
          attestation: 'none',
          authenticatorSelection: { residentKey: 'required', userVerification: 'required' },
        })
      }
      if (path === '/api/auth/passkey/verify-registration') {
        const passkey = { id: `pk-${world.passkeys.length + 1}`, name: b.name || 'Passkey', createdAt: new Date().toISOString(), backedUp: false }
        world.passkeys.push(passkey)
        return json(route, 200, passkey)
      }
      if (path === '/api/auth/passkey/update-passkey') {
        const found = world.passkeys.find((p) => p.id === b.id)
        if (found) found.name = b.name!
        return json(route, 200, { passkey: found })
      }
      if (path === '/api/auth/passkey/delete-passkey') {
        if (!world.fresh) return authError(route, 403, 'SESSION_NOT_FRESH', 'Sign in again to continue.')
        world.passkeys = world.passkeys.filter((p) => p.id !== b.id)
        return json(route, 200, { status: true })
      }
    }

    // ---- FastAPI ----
    if (path.startsWith('/api/') && !path.startsWith('/api/auth/')) {
      if (!user) return apiError(route, 401, 'unauthenticated', 'Sign in first.')
      if (path === '/api/me') return json(route, 200, meBody(user))
      // An empty server library (OP-030; e2e/library.spec.ts covers a full one).
      if (path === '/api/library') return json(route, 200, { assets: 0, favorites: 0, albums: 0, syncToken: '0', storage: world.storage ? 'connected' : 'not_connected' })
      if (path === '/api/assets') return json(route, 200, { items: [], nextCursor: null, syncToken: '0' })
      if (path === '/api/albums') return json(route, 200, [])
      if (path === '/api/changes') return json(route, 200, { assets: [], removedAssets: [], albums: [], removedAlbums: [], next: '0', more: false })
      if (path === '/api/uploads') return world.keys === 'ready' ? json(route, 200, []) : apiError(route, 409, 'setup_incomplete', 'Finish setup first.')
      if (path.startsWith('/api/admin/')) {
        if (user.role !== 'owner') return apiError(route, 403, 'forbidden', 'Owner only.')
        if (!world.fresh) return apiError(route, 403, 'reauth_required', 'Sign in again to continue.')
      }
      const keyStatus = () => ({ status: world.keys, message: '', keyFile: '/keys/openphotos.key', kitConfirmedAt: null, challenge: world.keys === 'ready' ? null : { purpose: 'setup', groups: world.challenge }, bucketKeys: { state: 'ok', missing: 0, checkedAt: '2026-12-21T10:00:00Z', problem: null }, backup: { state: 'ok', lastSuccessAt: '2026-12-21T03:00:00Z', problem: null, detail: null, failedAt: null } })
      if (path === '/api/admin/keys/state') return json(route, 200, { status: world.keys, masterKeyId: 'a1b2c3d4', keyFile: '/keys/openphotos.key', keySource: 'file' })
      if (path === '/api/admin/keys') return json(route, 200, keyStatus())
      if (path === '/api/admin/keys/setup') {
        if (world.keys !== 'setup_required') return apiError(route, 409, 'keys_already_set_up', 'Already set up.')
        world.keys = 'kit_unconfirmed'
        return json(route, 201, { kit: KIT, masterKeyId: 'a1b2c3d4', instanceId: 'inst-1', keyFile: '/keys/openphotos.key', challenge: { purpose: 'setup', groups: world.challenge }, warning: 'Keep this kit offline. It is shown only once.' })
      }
      if (path === '/api/admin/keys/challenge') return json(route, 200, { purpose: 'setup', groups: world.challenge })
      if (path === '/api/admin/keys/confirm') {
        const groups = (b as unknown as { groups: string[] }).groups
        const [a, c] = world.challenge
        if (groups[0] !== KIT_GROUPS[a - 1] || groups[1] !== KIT_GROUPS[c - 1]) return apiError(route, 400, 'kit_mismatch', 'Those groups do not match the recovery kit.')
        world.keys = 'ready'
        return json(route, 200, keyStatus())
      }
      if (path === '/api/admin/mail') return json(route, 200, { configured: world.mail !== null, host: world.mail && 'smtp.example.com', port: world.mail && 465, sender: world.mail && 'photos@example.com', testTo: user.email })
      if (path === '/api/admin/mail/test') return json(route, 202, { id: 'mt-1', status: 'waiting', reason: null, code: null })
      if (path === '/api/admin/mail/test/mt-1') return json(route, 200, { id: 'mt-1', reason: null, code: null, ...world.mail!.test })
      if (path === '/api/admin/storage/test') return json(route, 200, checkReport((body as { bucket: string }).bucket))
      if (path === '/api/admin/storage' && method === 'PUT') {
        const settings = body as { bucket: string; provider: string }
        const report = checkReport(settings.bucket)
        if (!report.canSave) return apiError(route, 422, 'storage_check_failed', 'The bucket did not pass the connection checks.', { report })
        world.storage = { provider: settings.provider, bucket: settings.bucket }
        return json(route, 200, { configured: true })
      }
      if (path === '/api/admin/storage' && method === 'GET') {
        if (!world.storage) return json(route, 200, { configured: false, source: 'none', provider: null, bucket: null, prefix: '', region: null, endpoint: null, pathStyle: false, credentials: { stored: false, kind: null, hint: null }, locked: false, lastCheckAt: null, report: null })
        return json(route, 200, {
          configured: true,
          source: 'database',
          provider: world.storage.provider,
          bucket: world.storage.bucket,
          prefix: 'openphotos/',
          region: 'eu-west-1',
          endpoint: null,
          pathStyle: false,
          credentials: { stored: true, kind: 'access_key', hint: 'AB12' },
          locked: false,
          lastCheckAt: '2026-12-21T10:00:00Z',
          report: checkReport(world.storage.bucket),
        })
      }
      if (path === '/api/admin/storage/distance') return json(route, 200, { location: 'iad01', region: 'ENAM', country: 'US', databaseMs: 2.1, bucketMs: 31 })
      if (path === '/api/admin/storage/recheck') return json(route, 200, checkReport(world.storage?.bucket ?? 'good'))
    }
    return json(route, 404, { code: 'NOT_FOUND', message: 'Not found.' })
  })
  return world
}

/**
 * Replaces the WebAuthn calls with fakes that answer at once: registration and sign-in return a minimal credential,
 * which the (mocked) server accepts. The real verification is covered by the auth service's tests.
 */
export async function stubWebAuthn(page: Page, { conditional = false }: { conditional?: boolean } = {}) {
  await page.addInitScript((conditionalAvailable) => {
    const buf = (text: string) => new TextEncoder().encode(text).buffer
    const credential = (response: object) => ({
      id: 'Y3JlZA',
      rawId: buf('cred'),
      type: 'public-key',
      authenticatorAttachment: 'platform',
      response,
      getClientExtensionResults: () => ({}),
    })
    const credentials = {
      create: async () =>
        credential({
          clientDataJSON: buf('{}'),
          attestationObject: buf('attestation'),
          getTransports: () => ['internal'],
          getPublicKeyAlgorithm: () => -7,
          getPublicKey: () => buf('key'),
          getAuthenticatorData: () => buf('auth'),
        }),
      get: async (options?: { mediation?: string; signal?: AbortSignal }) => {
        if (options?.mediation === 'conditional') {
          // Conditional UI waits for the user to pick a passkey from the autofill list; here nobody does.
          return new Promise((_resolve, reject) => options.signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError'))))
        }
        return credential({ clientDataJSON: buf('{}'), authenticatorData: buf('auth'), signature: buf('sig'), userHandle: buf('user') })
      },
    }
    Object.defineProperty(navigator, 'credentials', { value: credentials, configurable: true })
    const PKC = (window as unknown as { PublicKeyCredential?: Record<string, unknown> }).PublicKeyCredential
    if (PKC) PKC.isConditionalMediationAvailable = async () => conditionalAvailable
    else {
      Object.defineProperty(window, 'PublicKeyCredential', {
        value: Object.assign(function PublicKeyCredential() {}, { isConditionalMediationAvailable: async () => conditionalAvailable }),
        configurable: true,
      })
    }
  }, conditional)
}
