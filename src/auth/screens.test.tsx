import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { afterFirstPictures } from '../grid/firstPictures'
import { member, mockServer, owner, signedInRoutes } from '../test/server'
import { renderApp, where } from '../test/renderApp'

afterEach(() => {
  vi.restoreAllMocks()
})

const signedOut = (extra: Record<string, unknown> = {}) => ({
  ...signedInRoutes(),
  'GET /api/auth/get-session': { body: null },
  ...extra,
})

describe('sign-in', () => {
  it('sends a signed-out visitor to /sign-in and returns to the page afterwards', async () => {
    let signedIn = false
    const server = mockServer({
      ...signedInRoutes(),
      'GET /api/auth/get-session': () => (signedIn ? (signedInRoutes()['GET /api/auth/get-session'] as { body: unknown }) : { body: null }),
      'POST /api/auth/sign-in/email': () => {
        signedIn = true
        return { body: { redirect: false, token: 't', user: { id: 'u1' } } }
      },
    })
    renderApp('/albums?q=sea')
    await screen.findByRole('heading', { name: 'Sign in' })
    expect(where().pathname).toBe('/sign-in')
    expect(new URLSearchParams(where().search).get('next')).toBe('/albums?q=sea')

    await userEvent.type(screen.getByLabelText('Email'), 'owner@example.com')
    await userEvent.type(screen.getByLabelText('Password'), 'correct horse battery')
    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }))

    await waitFor(() => expect(where().pathname).toBe('/albums'))
    expect(where().search).toBe('?q=sea')
    const post = server.find('POST', '/api/auth/sign-in/email')[0]!
    expect(post.headers['x-openphotos-csrf']).toBe('1')
    expect(post.body).toMatchObject({ email: 'owner@example.com', password: 'correct horse battery' })
  })

  it('makes whoever signs in next see their pictures first again', async () => {
    mockServer(signedOut())
    const run = vi.fn()
    afterFirstPictures(run) // someone's pictures were there
    expect(run).toHaveBeenCalledTimes(1)
    renderApp('/sign-in')
    await screen.findByRole('heading', { name: 'Sign in' })
    // The pictures are forgotten in an effect of the signed-out screen, which may run after its heading is on the page.
    await waitFor(() => {
      const later = vi.fn()
      afterFirstPictures(later)()
      expect(later).not.toHaveBeenCalled()
    })
  })

  it('answers a wrong password and an unknown email with the same message, and focuses the summary', async () => {
    mockServer({
      ...signedOut(),
      'POST /api/auth/sign-in/email': { status: 401, body: { code: 'INVALID_EMAIL_OR_PASSWORD', message: 'Invalid email or password' } },
    })
    renderApp('/sign-in')
    await screen.findByRole('heading', { name: 'Sign in' })
    await userEvent.type(screen.getByLabelText('Email'), 'nobody@example.com')
    await userEvent.type(screen.getByLabelText('Password'), 'wrong password here')
    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }))
    const summary = await screen.findByRole('alert')
    expect(within(summary).getByText('The email or password is not correct.')).toBeInTheDocument()
    expect(summary).toHaveFocus()
  })

  it('shows when to retry after a rate limit', async () => {
    mockServer({
      ...signedOut(),
      'POST /api/auth/sign-in/email': { status: 429, body: { message: 'Too many requests' }, headers: { 'X-Retry-After': '42' } },
    })
    renderApp('/sign-in')
    await screen.findByRole('heading', { name: 'Sign in' })
    await userEvent.type(screen.getByLabelText('Email'), 'a@example.com')
    await userEvent.type(screen.getByLabelText('Password'), 'whatever it is')
    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }))
    expect(await screen.findByText('Too many attempts. Try again in 42 seconds.')).toBeInTheDocument()
  })

  it('lists empty fields in an error summary linked to the fields', async () => {
    mockServer(signedOut())
    renderApp('/sign-in')
    await screen.findByRole('heading', { name: 'Sign in' })
    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }))
    const link = await screen.findByRole('link', { name: 'Enter your email address.' })
    await userEvent.click(link)
    expect(screen.getByLabelText('Email')).toHaveFocus()
    expect(screen.getByLabelText('Email')).toHaveAttribute('aria-invalid', 'true')
  })

  it('has password-manager and passkey friendly fields', async () => {
    mockServer(signedOut())
    renderApp('/sign-in')
    await screen.findByRole('heading', { name: 'Sign in' })
    expect(screen.getByLabelText('Email')).toHaveAttribute('autocomplete', 'username webauthn')
    expect(screen.getByLabelText('Password')).toHaveAttribute('autocomplete', 'current-password')
  })
})

describe('guards', () => {
  it('shows "cannot reach your server" with retry', async () => {
    mockServer({ 'GET /api/health': { body: { status: 'ok' } } })
    renderApp('/')
    expect(await screen.findByRole('heading', { name: 'Cannot reach your server' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument()
  })

  it('sends a fresh server to /setup', async () => {
    mockServer({ 'GET /api/health': { body: { status: 'ok' } }, 'GET /api/auth/get-session': { body: null }, 'GET /api/auth/setup/status': { body: { needsSetup: true, setupTokenRequired: true } } })
    renderApp('/albums')
    expect(await screen.findByRole('heading', { name: 'Set up your server' })).toBeInTheDocument()
    expect(where().pathname).toBe('/setup/token')
  })

  it('holds an owner in the wizard until the kit is set up', async () => {
    mockServer({
      ...signedInRoutes(),
      'GET /api/admin/keys/state': { body: { status: 'setup_required', keyFile: null, keySource: 'file', masterKeyId: null } },
    })
    renderApp('/')
    expect(await screen.findByRole('heading', { name: 'Your recovery kit' })).toBeInTheDocument()
    expect(where().pathname).toBe('/setup/kit')
  })

  it('external key mode: registers the configured key, shows no kit, and confirms two groups of the saved kit', async () => {
    let keys: 'setup_required' | 'kit_unconfirmed' | 'ready' = 'setup_required'
    const status = () => ({
      body: {
        status: keys,
        message: '',
        masterKeyId: '0123456789abcdef',
        keyFile: null,
        keySource: 'environment',
        kitConfirmedAt: keys === 'ready' ? '2026-12-22T00:00:00Z' : null,
        challenge: keys === 'kit_unconfirmed' ? { purpose: 'setup', groups: [2, 7] } : null,
      },
    })
    const server = mockServer({
      ...signedInRoutes(),
      'GET /api/admin/keys/state': status,
      'POST /api/admin/keys/setup': () => {
        keys = 'kit_unconfirmed'
        return {
          status: 201,
          body: { kit: null, masterKeyId: '0123456789abcdef', instanceId: 'i1', keyFile: null, external: true, challenge: { purpose: 'setup', groups: [2, 7] }, warning: 'w' },
        }
      },
      'POST /api/admin/keys/challenge': { body: { purpose: 'setup', groups: [2, 7] } },
      'POST /api/admin/keys/confirm': () => {
        keys = 'ready'
        return status()
      },
      'GET /api/admin/storage': { body: { configured: false, source: 'none' } },
    })
    renderApp('/')
    expect(await screen.findByRole('heading', { name: 'Your master key is managed outside OpenPhotos' })).toBeInTheDocument()
    expect(where().pathname).toBe('/setup/kit')
    // Nothing to create, print or download: the key ID to compare with what keys init printed.
    expect(screen.getByText('0123456789abcdef')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Create my recovery kit' })).not.toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Download kit' })).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: 'Use this key' }))
    expect(await screen.findByRole('heading', { name: 'Confirm your recovery kit' })).toBeInTheDocument()
    expect(where().pathname).toBe('/setup/confirm')
    expect(server.find('POST', '/api/admin/keys/setup')).toHaveLength(1)
    expect(screen.getByText(/printed by openphotos keys init/)).toBeInTheDocument()
    expect(screen.queryByText(/key file on the server/)).not.toBeInTheDocument()

    await userEvent.type(await screen.findByLabelText('Group 2'), 'bbbbb')
    await userEvent.type(screen.getByLabelText('Group 7'), 'GGGGG')
    await userEvent.click(screen.getByRole('button', { name: 'Confirm kit' }))
    expect(await screen.findByRole('heading', { name: 'Connect your bucket' })).toBeInTheDocument()
    const [confirm] = server.find('POST', '/api/admin/keys/confirm')
    expect(confirm?.body).toEqual({ groups: ['BBBBB', 'GGGGG'] })
    expect(confirm?.headers['x-openphotos-csrf']).toBe('1')
  })

  it('tells a member the owner is finishing setup', async () => {
    mockServer({
      ...signedInRoutes(member),
      'GET /api/uploads': { status: 409, body: { detail: { code: 'setup_incomplete', message: 'Finish setup first' } } },
    })
    renderApp('/')
    expect(await screen.findByRole('heading', { name: 'The owner is finishing setup' })).toBeInTheDocument()
  })

  it('keeps local mode when there is no server', async () => {
    vi.stubEnv('VITE_OPENPHOTOS_UPLOADS', '')
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response('<html></html>', { headers: { 'Content-Type': 'text/html' } }))
    renderApp('/sign-in')
    await waitFor(() => expect(where().pathname).toBe('/'))
    expect(screen.queryByRole('link', { name: 'Account' })).not.toBeInTheDocument()
  })
})

describe('start', () => {
  const pending = () => {
    let answer: (response: Response) => void = () => {}
    vi.stubEnv('VITE_OPENPHOTOS_UPLOADS', '')
    vi.spyOn(globalThis, 'fetch').mockImplementation(() => new Promise((resolve) => (answer = resolve)))
    return { answer: (response: Response) => answer(response) }
  }

  it('never shows the browser-only library before it is certain there is no server', async () => {
    const health = pending()
    renderApp('/')
    expect(await screen.findByText('Connecting to your server', { selector: 'li' })).toHaveAttribute('data-state', 'running')
    expect(screen.queryByRole('button', { name: 'Add photos' })).not.toBeInTheDocument()
    expect(screen.queryByText('Your library is quiet')).not.toBeInTheDocument()
    health.answer(new Response('<html></html>', { headers: { 'Content-Type': 'text/html' } }))
    expect(await screen.findByText('Your library is quiet')).toBeInTheDocument()
  })

  it('says the server is starting while the edge answers for it, and goes on by itself', async () => {
    const health = pending()
    renderApp('/')
    await screen.findByText('Connecting to your server', { selector: 'li' })
    health.answer(new Response(null, { status: 503, headers: { 'Retry-After': '1' } }))
    expect(await screen.findByText('Your server is starting. This can take a minute or two.')).toBeInTheDocument()
    mockServer(signedOut())
    expect(await screen.findByRole('heading', { name: 'Sign in' })).toBeInTheDocument()
  })
})

describe('invite', () => {
  const routes = (extra: Record<string, unknown> = {}) => ({
    ...signedOut(),
    'POST /api/auth/link/inspect': { body: { purpose: 'invite', role: 'member', expiresAt: '2027-01-01T00:00:00Z', email: null, name: null, invitedBy: null } },
    ...extra,
  })

  it('needs the operator acknowledgement and matching passwords', async () => {
    mockServer(routes())
    renderApp('/invite/tok123')
    await userEvent.type(await screen.findByLabelText('Email'), 'new@example.com')
    await userEvent.type(screen.getByLabelText('Name'), 'Nia')
    await userEvent.type(screen.getByLabelText('New password'), 'a long enough password')
    await userEvent.type(screen.getByLabelText('Confirm new password'), 'something else entirely')
    await userEvent.click(screen.getByRole('button', { name: 'Create my account' }))
    const summary = await screen.findByRole('alert')
    expect(within(summary).getByText('The two passwords do not match.')).toBeInTheDocument()
    expect(within(summary).getByText('Confirm that you understand this to continue.')).toBeInTheDocument()
  })

  it('accepts the invite with the token from the URL', async () => {
    const server = mockServer(routes({ 'POST /api/auth/invite/accept': { status: 201, body: { user: {} } } }))
    renderApp('/invite/tok123')
    await userEvent.type(await screen.findByLabelText('Email'), 'new@example.com')
    await userEvent.type(screen.getByLabelText('Name'), 'Nia')
    await userEvent.type(screen.getByLabelText('New password'), 'a long enough password')
    await userEvent.type(screen.getByLabelText('Confirm new password'), 'a long enough password')
    await userEvent.click(screen.getByRole('checkbox'))
    await userEvent.click(screen.getByRole('button', { name: 'Create my account' }))
    await waitFor(() => expect(server.find('POST', '/api/auth/invite/accept')).toHaveLength(1))
    expect(server.find('POST', '/api/auth/invite/accept')[0]!.body).toMatchObject({ token: 'tok123', acknowledgeOperatorAccess: true, email: 'new@example.com' })
  })

  it('names who sent the invite', async () => {
    mockServer(routes({ 'POST /api/auth/link/inspect': { body: { purpose: 'invite', role: 'member', expiresAt: '2027-01-01T00:00:00Z', email: null, name: null, invitedBy: 'Olive' } } }))
    renderApp('/invite/tok123')
    expect(await screen.findByText(/invited to OpenPhotos by Olive/)).toBeInTheDocument()
  })

  it('says so when the link is used up', async () => {
    mockServer(routes({ 'POST /api/auth/link/inspect': { status: 410, body: { code: 'LINK_USED', message: 'used' } } }))
    renderApp('/invite/old')
    expect(await screen.findByText('This link has already been used.')).toBeInTheDocument()
  })
})

describe('admin users', () => {
  const users = [
    { id: owner.id, name: 'Olive', email: owner.email, role: 'owner', banned: false },
    { id: 'u2', name: 'Max', email: 'm@example.com', role: 'member', banned: false },
  ]
  const routes = (extra: Record<string, unknown> = {}) => ({
    ...signedInRoutes(),
    'GET /api/auth/admin/list-users': { body: { users, total: 2 } },
    'GET /api/auth/invite/list': { body: [] },
    ...extra,
  })

  it('does not let an owner change their own role, and sends role changes with the CSRF header', async () => {
    const server = mockServer(routes({ 'POST /api/auth/admin/set-role': { body: { user: { id: 'u2', role: 'admin' } } } }))
    renderApp('/admin/users')
    await screen.findByRole('heading', { name: 'Users' })
    const own = await screen.findByLabelText('Role of Olive')
    expect(own).toBeDisabled()
    await userEvent.selectOptions(screen.getByLabelText('Role of Max'), 'admin')
    await waitFor(() => expect(server.find('POST', '/api/auth/admin/set-role')).toHaveLength(1))
    const call = server.find('POST', '/api/auth/admin/set-role')[0]!
    expect(call.body).toMatchObject({ userId: 'u2', role: 'admin' })
    expect(call.headers['x-openphotos-csrf']).toBe('1')
  })

  it('creates an invite with a role and shows the link', async () => {
    const server = mockServer(
      routes({
        'POST /api/auth/invite/create': { status: 201, body: { id: 'i1', purpose: 'invite', role: 'admin', token: 'abc', link: 'http://localhost:5173/invite#abc', expiresAt: '2027-01-01T00:00:00Z' } },
      }),
    )
    renderApp('/admin/users')
    await screen.findByRole('heading', { name: 'Users' })
    await userEvent.selectOptions(await screen.findByLabelText('Role'), 'admin')
    await userEvent.click(screen.getByRole('button', { name: 'Create invite link' }))
    expect(await screen.findByDisplayValue('http://localhost:5173/invite#abc')).toBeInTheDocument()
    expect(server.find('POST', '/api/auth/invite/create')[0]!.body).toEqual({ role: 'admin' })
  })

  it('shows server errors and offers a new sign-in when the session is not fresh', async () => {
    mockServer(
      routes({ 'POST /api/auth/admin/ban-user': { status: 403, body: { code: 'SESSION_NOT_FRESH', message: 'Sign in again to continue.' } } }),
    )
    renderApp('/admin/users')
    await userEvent.click(await screen.findByRole('button', { name: 'Disable Max' }))
    expect(await screen.findByRole('button', { name: 'Sign in again' })).toBeInTheDocument()
  })
})

describe('account', () => {
  it('lists passkeys and renames one', async () => {
    const server = mockServer({
      ...signedInRoutes(),
      'GET /api/auth/list-sessions': { body: [] },
      'GET /api/auth/passkey/list-user-passkeys': { body: [{ id: 'pk1', name: 'Laptop', createdAt: '2026-01-01T00:00:00Z', backedUp: true }] },
      'POST /api/auth/passkey/update-passkey': { body: { passkey: { id: 'pk1', name: 'Work laptop' } } },
    })
    renderApp('/account')
    await screen.findByText('Laptop')
    await userEvent.click(screen.getByRole('button', { name: 'Rename Laptop' }))
    const input = screen.getByLabelText('Passkey name')
    await userEvent.clear(input)
    await userEvent.type(input, 'Work laptop')
    await userEvent.click(within(input.closest('form')!).getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(server.find('POST', '/api/auth/passkey/update-passkey')).toHaveLength(1))
    expect(server.find('POST', '/api/auth/passkey/update-passkey')[0]!.body).toMatchObject({ id: 'pk1', name: 'Work laptop' })
  })

  it('asks to sign in again when removing a passkey needs a fresh session', async () => {
    mockServer({
      ...signedInRoutes(),
      'GET /api/auth/list-sessions': { body: [] },
      'GET /api/auth/passkey/list-user-passkeys': { body: [{ id: 'pk1', name: 'Laptop', createdAt: '2026-01-01T00:00:00Z' }] },
      'POST /api/auth/passkey/delete-passkey': { status: 403, body: { code: 'SESSION_NOT_FRESH', message: 'Sign in again to continue.' } },
    })
    renderApp('/account')
    await userEvent.click(await screen.findByRole('button', { name: 'Remove Laptop' }))
    const dialog = screen.getByRole('dialog', { hidden: true })
    await userEvent.click(within(dialog).getByRole('button', { name: 'Remove', hidden: true }))
    expect(await screen.findByRole('button', { name: 'Sign in again' })).toBeInTheDocument()
  })
})
