import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { AlbumRow, AssetRow } from './store/api'
import type { Share } from './sharing/api'
import { row } from './test/library'
import { renderApp, where } from './test/renderApp'
import { member, mockServer, signedInRoutes } from './test/server'

// Sharing albums by email and Shared with me (SHR-5), against a mocked server.

const NOW = '2026-12-21T10:00:00Z'
const photo = (n: number, over: Partial<AssetRow> = {}) =>
  row({ id: `p${n}`, sortKey: `2024-01-01T00:00:00.${String(n).padStart(6, '0')}`, fileName: `IMG_${n}.jpg`, ...over })

function album(over: Partial<AlbumRow> = {}): AlbumRow {
  return { id: 'al1', name: 'Goa', count: 2, cover: null, coverAssetId: null, createdAt: NOW, updatedAt: NOW, role: 'owner', sharedWith: 0, ...over }
}

function share(over: Partial<Share> = {}): Share {
  return { id: 's1', email: 'max@example.com', name: 'Max Mustermann', userId: 'u2', role: 'viewer', status: 'active', createdAt: NOW, acceptedAt: NOW, inviteExpiresAt: null, ...over }
}

/** An owner with album al1 (two photos) and the share routes; `answer` decides each POST. */
function serveOwner(answer: (body: { email: string; role: string }) => { status: number; body: unknown }) {
  const shares: Share[] = []
  const rows = [photo(2), photo(1)]
  const server = mockServer({
    ...signedInRoutes(),
    'GET /api/library': { body: { assets: 2, favorites: 0, albums: 1, syncToken: '1' } },
    'GET /api/assets': { body: { items: rows, nextCursor: null, syncToken: '1' } },
    'GET /api/albums': () => ({ body: [album({ sharedWith: shares.length })] }),
    'GET /api/shared-albums': { body: [] },
    'GET /api/albums/al1/shares': () => ({ body: shares }),
    'POST /api/albums/al1/shares': ({ body }) => {
      const reply = answer(body as { email: string; role: string })
      const made = (reply.body as { share?: Share }).share
      if (made && reply.status < 300) {
        const at = shares.findIndex((s) => s.id === made.id)
        if (at >= 0) shares[at] = made
        else shares.push(made)
      }
      return reply
    },
    'PATCH /api/albums/al1/shares/s1': ({ body }) => {
      shares[0] = { ...shares[0]!, ...(body as Partial<Share>) }
      return { body: shares[0] }
    },
    'DELETE /api/albums/al1/shares/s1': () => {
      shares.splice(0, 1)
      return { status: 204 }
    },
  })
  return { server, shares }
}

const openDialog = async (user: ReturnType<typeof userEvent.setup>) => {
  renderApp('/albums/al1')
  await user.click(await screen.findByRole('button', { name: 'Share' }))
  return screen.getByRole('dialog', { name: 'Share “Goa”' })
}

afterEach(() => {
  vi.restoreAllMocks()
  sessionStorage.clear()
})

describe('sharing an album (owner)', { timeout: 20_000 }, () => {
  it('shares with someone who has an account, changes their role and removes them after a confirmation', async () => {
    const { server } = serveOwner(({ role }) => ({ status: 201, body: { status: 'shared', share: share({ role: role as Share['role'] }), inviteUrl: null, inviteExpiresAt: null, emailSent: true } }))
    const user = userEvent.setup()
    const dialog = await openDialog(user)
    expect(within(dialog).getByText('Not shared with anyone yet.')).toBeInTheDocument()
    await user.type(within(dialog).getByLabelText('Email address'), '  Max@Example.com ')
    await user.click(within(dialog).getByRole('radio', { name: 'Can add photos' }))
    await user.click(within(dialog).getByRole('button', { name: 'Share' }))
    await waitFor(() => expect(within(dialog).getAllByText('Shared with Max Mustermann').length).toBeGreaterThan(0))
    expect(server.find('POST', '/api/albums/al1/shares')[0]!.body).toEqual({ email: 'Max@Example.com', role: 'contributor', includeLocation: false, sendUncleaned: false })
    expect(server.find('POST', '/api/albums/al1/shares')[0]!.headers['x-openphotos-csrf']).toBe('1')
    const people = within(dialog).getByRole('region', { name: 'People with access' })
    expect(await within(people).findByText('Max Mustermann')).toBeInTheDocument()

    await user.selectOptions(within(people).getByLabelText('What Max Mustermann can do'), 'Can view')
    await waitFor(() => expect(server.find('PATCH', '/api/albums/al1/shares/s1')[0]?.body).toEqual({ role: 'viewer' }))

    await user.click(within(people).getByRole('button', { name: 'Remove Max Mustermann' }))
    const confirm = screen.getByRole('dialog', { name: 'Remove Max Mustermann?' })
    expect(confirm).toHaveTextContent('They lose access immediately. Files they already downloaded stay with them.')
    await user.click(within(confirm).getByRole('button', { name: 'Remove access' }))
    await waitFor(() => expect(server.find('DELETE', '/api/albums/al1/shares/s1')).toHaveLength(1))
    expect(await within(dialog).findByText('Not shared with anyone yet.')).toBeInTheDocument()
  })

  it('includes locations only when switched on, and asks about files they cannot be removed from', async () => {
    const { server } = serveOwner(({ email, role, ...location }) => ({
      status: 201,
      body: { status: 'shared', share: share({ email, role: role as Share['role'], ...location }), inviteUrl: null, inviteExpiresAt: null, emailSent: true },
    }))
    server.routes['GET /api/albums/al1/location'] = { body: { files: 5, notRemovable: 2, unchecked: 0, includeLocation: null, sendUncleaned: null } }
    const user = userEvent.setup()
    const dialog = await openDialog(user)
    const include = within(dialog).getByRole('checkbox', { name: 'Include location' })
    expect(include).not.toBeChecked()
    expect(include).toHaveAccessibleDescription(/not where they were taken: it isn’t shown, and it is removed from the files they download/)
    const anyway = await within(dialog).findByRole('checkbox', { name: 'Allow those downloads anyway, location included' })
    expect(anyway).toHaveAccessibleDescription(/can’t be removed from 2 of your files here/)
    // Including locations covers those files too, so there is nothing left to ask.
    await user.click(include)
    expect(include).toHaveAccessibleDescription(/They see where each of your photos was taken/)
    expect(anyway).not.toBeInTheDocument()
    await user.type(within(dialog).getByLabelText('Email address'), 'max@example.com')
    await user.click(within(dialog).getByRole('button', { name: 'Share' }))
    await waitFor(() =>
      expect(server.find('POST', '/api/albums/al1/shares')[0]?.body).toEqual({ email: 'max@example.com', role: 'viewer', includeLocation: true, sendUncleaned: false }),
    )
    // The next person starts without again.
    await waitFor(() => expect(include).not.toBeChecked())

    const people = within(dialog).getByRole('region', { name: 'People with access' })
    const forMax = await within(people).findByRole('checkbox', { name: 'Include location for Max Mustermann' })
    expect(forMax).toBeChecked()
    await user.click(forMax)
    await waitFor(() => expect(server.find('PATCH', '/api/albums/al1/shares/s1')[0]?.body).toEqual({ includeLocation: false }))
    await user.click(await within(people).findByRole('checkbox', { name: 'Allow those downloads anyway, location included, for Max Mustermann' }))
    await waitFor(() => expect(server.find('PATCH', '/api/albums/al1/shares/s1')[1]?.body).toEqual({ sendUncleaned: true }))
  })

  it('invites a new email: the link to copy, its expiry, and a fresh link from Copy link again', async () => {
    let n = 0
    serveOwner(({ email }) => {
      n++
      return {
        status: n === 1 ? 201 : 200,
        body: {
          status: 'invited',
          share: share({ email, name: null, userId: null, status: 'pending', acceptedAt: null, inviteExpiresAt: '2026-12-28T10:00:00Z' }),
          inviteUrl: `https://photos.example/invite#tok${n}`,
          inviteExpiresAt: '2026-12-28T10:00:00Z',
          emailSent: false,
        },
      }
    })
    const user = userEvent.setup()
    const dialog = await openDialog(user)
    await user.type(within(dialog).getByLabelText('Email address'), 'new@example.com')
    await user.click(within(dialog).getByRole('button', { name: 'Share' }))
    expect(await within(dialog).findByLabelText('Sign-up link for new@example.com')).toHaveValue('https://photos.example/invite#tok1')
    expect(dialog).toHaveTextContent('new@example.com doesn’t have an account yet.')
    expect(dialog).toHaveTextContent('They’ll need to create an account with this email; the link expires Dec 28, 2026.')
    expect(dialog).toHaveTextContent('Send them this link yourself.')
    const people = within(dialog).getByRole('region', { name: 'People with access' })
    await waitFor(() => expect(people).toHaveTextContent('Invited'))
    expect(people).toHaveTextContent('Link expires Dec 28, 2026.')

    await user.click(within(people).getByRole('button', { name: 'Copy link again for new@example.com' }))
    await waitFor(() => expect(within(people).getByLabelText('Sign-up link for new@example.com')).toHaveValue('https://photos.example/invite#tok2'))
    expect(people).toHaveTextContent('This is a new link; the one you sent before no longer works.')
  })

  it('maps error codes to the email field or a message', async () => {
    const errors: Record<string, { status: number; body: unknown; headers?: Record<string, string> }> = {
      'me@example.com': { status: 400, body: { detail: { code: 'cannot_share_with_self', message: 'x' } } },
      'nobody@example.com': { status: 403, body: { detail: { code: 'invite_required', message: 'x' } } },
      'fast@example.com': { status: 429, body: { detail: { code: 'rate_limited', message: 'x' } }, headers: { 'Retry-After': '30' } },
    }
    serveOwner(({ email }) => errors[email]!)
    const user = userEvent.setup()
    const dialog = await openDialog(user)
    const field = within(dialog).getByLabelText('Email address')

    await user.click(within(dialog).getByRole('button', { name: 'Share' }))
    expect(dialog).toHaveTextContent('Enter the email address of the person to share with.')
    await user.type(field, 'not-an-email')
    await user.click(within(dialog).getByRole('button', { name: 'Share' }))
    expect(dialog).toHaveTextContent('Enter an email address like name@example.com.')
    expect(field).toHaveAttribute('aria-invalid', 'true')

    await user.clear(field)
    await user.type(field, 'me@example.com')
    await user.click(within(dialog).getByRole('button', { name: 'Share' }))
    expect(await within(dialog).findByText(/That is your own email address/)).toBeInTheDocument()

    await user.clear(field)
    await user.type(field, 'nobody@example.com')
    await user.click(within(dialog).getByRole('button', { name: 'Share' }))
    expect(await within(dialog).findByText(/Ask an admin of this server to invite them/)).toBeInTheDocument()

    await user.clear(field)
    await user.type(field, 'fast@example.com')
    await user.click(within(dialog).getByRole('button', { name: 'Share' }))
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('Too many attempts. Try again in 30 seconds.')
  })

  it('asks to sign in again for an invite (reauth_required) and keeps the share to retry', async () => {
    serveOwner(() => ({ status: 403, body: { detail: { code: 'reauth_required', message: 'x' } } }))
    const user = userEvent.setup()
    const dialog = await openDialog(user)
    await user.type(within(dialog).getByLabelText('Email address'), 'new@example.com')
    await user.click(within(dialog).getByRole('button', { name: 'Share' }))
    const alert = await within(dialog).findByText(/Inviting someone new needs a recent sign-in/)
    await user.click(within(alert.closest('.inline-alert') as HTMLElement).getByRole('button', { name: 'Sign in again' }))
    expect(JSON.parse(sessionStorage.getItem('openphotos.pendingShare')!)).toEqual({ albumId: 'al1', email: 'new@example.com', role: 'viewer', location: { includeLocation: false, sendUncleaned: false } })
    await waitFor(() => expect(where().pathname).toBe('/sign-in'))
    expect(where().search).toBe(`?next=${encodeURIComponent('/albums/al1')}`)
  })

  it('back from signing in, the dialog opens by itself and sends the share', async () => {
    sessionStorage.setItem('openphotos.pendingShare', JSON.stringify({ albumId: 'al1', email: 'new@example.com', role: 'contributor' }))
    const { server } = serveOwner(({ email, role }) => ({
      status: 201,
      body: { status: 'invited', share: share({ email, role: role as Share['role'], name: null, userId: null, status: 'pending' }), inviteUrl: 'https://x/invite#t', inviteExpiresAt: null, emailSent: true },
    }))
    renderApp('/albums/al1')
    const dialog = await screen.findByRole('dialog', { name: 'Share “Goa”' })
    expect(await within(dialog).findByText('Email sent.')).toBeInTheDocument()
    expect(server.find('POST', '/api/albums/al1/shares')[0]!.body).toEqual({ email: 'new@example.com', role: 'contributor' })
    expect(sessionStorage.getItem('openphotos.pendingShare')).toBeNull()
  })

  it('shows the people it is shared with as initials in the header, with +N', async () => {
    const people = ['Ana Lima', 'Bo Chen', 'Cy Dee', 'Di Eve', 'Ed Fay'].map((name, i) => share({ id: `s${i}`, name, email: `${i}@x.org` }))
    mockServer({
      ...signedInRoutes(),
      'GET /api/albums': { body: [album({ sharedWith: 5 })] },
      'GET /api/shared-albums': { body: [] },
      'GET /api/albums/al1/shares': { body: people },
    })
    renderApp('/albums/al1')
    const row = await screen.findByRole('button', { name: 'Shared with 5 people' })
    expect(row).toHaveTextContent('ALBCCDDE+1')
  })
})

describe('Shared with me (recipient)', { timeout: 20_000 }, () => {
  const theirs = { mine: false, ownerName: 'Olive' }
  const others = [photo(12, { fileName: 'OTHER_12.jpg', ...theirs }), photo(11, { fileName: 'OTHER_11.jpg', ...theirs })]
  function serveRecipient(role: 'viewer' | 'contributor', extra: AssetRow[] = []) {
    let shared: AlbumRow[] = [album({ id: 'sh1', name: 'Wedding', role, ownerName: 'Olive', sharedWith: null, sharedAt: NOW })]
    return mockServer({
      ...signedInRoutes(member as never),
      'GET /api/library': { body: { assets: 1, favorites: 0, albums: 0, syncToken: '1' } },
      'GET /api/assets': ({ query }) => ({ body: { items: query.get('album') === 'sh1' ? [...extra, ...others] : [photo(1, { fileName: 'MINE_1.jpg' })], nextCursor: null, syncToken: '1' } }),
      'GET /api/shared-albums': () => ({ body: shared }),
      'DELETE /api/shared-albums/sh1': () => {
        shared = []
        return { status: 204 }
      },
      'POST /api/albums/sh1/assets': { body: { count: 1 } },
      'POST /api/albums/sh1/assets/remove': { body: { count: 1 } },
    })
  }

  it('lists albums shared with me with owner, count and role, and a first-visit hint', async () => {
    serveRecipient('viewer')
    const user = userEvent.setup()
    renderApp('/shared')
    expect(await screen.findByRole('heading', { level: 1, name: 'Shared with me' })).toBeInTheDocument()
    const card = await screen.findByRole('link', { name: /Wedding/ })
    expect(card).toHaveTextContent('Shared by Olive')
    expect(card).toHaveTextContent('2 photos')
    expect(card).toHaveTextContent('Can view')
    const hint = screen.getByRole('note', { name: 'Albums people share with you' })
    await user.click(within(hint).getByRole('button', { name: 'Got it' }))
    expect(screen.queryByRole('note')).not.toBeInTheDocument()
    expect(localStorage.getItem('openphotos.sharedHint')).toBe('1')
  })

  it('opens a shared album read-only for a viewer: download only, no rename, share, favorite or trash', async () => {
    serveRecipient('viewer')
    const user = userEvent.setup()
    renderApp('/shared/sh1')
    expect(await screen.findByRole('heading', { level: 1, name: 'Wedding' })).toBeInTheDocument()
    await waitFor(() => expect(within(screen.getByRole('grid')).getAllByRole('gridcell')).toHaveLength(2))
    expect(screen.getByRole('button', { name: 'Download album' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Rename album' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Delete album' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Share' })).not.toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Add photos' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Favorite OTHER/ })).not.toBeInTheDocument()

    await user.click(screen.getByRole('checkbox', { name: 'Select OTHER_12' }))
    const bar = screen.getByRole('toolbar', { name: 'Selection actions' })
    expect(within(bar).getAllByRole('button').map((b) => b.textContent)).toEqual(['Download', ''])
    await user.keyboard('{Escape}')

    await user.click(screen.getByRole('button', { name: 'Open OTHER_11' }))
    const viewer = screen.getByRole('dialog', { name: 'OTHER_11' })
    expect(within(viewer).getByRole('link', { name: 'Download original' })).toHaveAttribute('href', '/api/assets/p11/original?download=1')
    expect(within(viewer).queryByRole('button', { name: 'Favorite' })).not.toBeInTheDocument()
    expect(within(viewer).queryByRole('button', { name: 'Move to Trash' })).not.toBeInTheDocument()
    expect(within(viewer).queryByRole('button', { name: 'Add to album' })).not.toBeInTheDocument()
  })

  it('a contributor gets Add photos from their own library', async () => {
    const server = serveRecipient('contributor')
    const user = userEvent.setup()
    renderApp('/shared/sh1')
    await user.click(await screen.findByRole('link', { name: 'Add photos' }))
    expect(where().pathname).toBe('/shared/sh1/add')
    await user.click(await screen.findByRole('button', { name: 'Open MINE_1' }))
    await user.click(screen.getByRole('button', { name: 'Add 1 photo' }))
    await waitFor(() => expect(where().pathname).toBe('/shared/sh1'))
    expect(server.find('POST', '/api/albums/sh1/assets')[0]!.body).toEqual({ assetIds: ['p1'] })
  })

  it('says whose photo it is in the viewer, and lets a contributor remove only their own', async () => {
    const server = serveRecipient('contributor', [photo(13, { fileName: 'MINE_13.jpg' })])
    const user = userEvent.setup()
    renderApp('/shared/sh1')
    await waitFor(() => expect(within(screen.getByRole('grid')).getAllByRole('gridcell')).toHaveLength(3))

    await user.click(screen.getByRole('button', { name: 'Open OTHER_11' }))
    expect(within(screen.getByRole('dialog', { name: 'OTHER_11' })).getByText(/Added by Olive/)).toBeInTheDocument()
    await user.keyboard('{Escape}')
    await user.click(screen.getByRole('button', { name: 'Open MINE_13' }))
    expect(within(screen.getByRole('dialog', { name: 'MINE_13' })).queryByText(/Added by/)).not.toBeInTheDocument()
    await user.keyboard('{Escape}')

    await user.click(screen.getByRole('checkbox', { name: 'Select MINE_13' }))
    await user.click(screen.getByRole('checkbox', { name: 'Select OTHER_12' }))
    const bar = screen.getByRole('toolbar', { name: 'Selection actions' })
    const remove = within(bar).getByRole('button', { name: 'Remove from album' })
    expect(remove).toHaveAttribute('aria-disabled', 'true')
    await user.click(remove)
    expect(server.find('POST', '/api/albums/sh1/assets/remove')).toHaveLength(0)

    await user.click(screen.getByRole('checkbox', { name: 'Select OTHER_12' }))
    expect(within(bar).getByRole('button', { name: 'Remove from album' })).not.toHaveAttribute('aria-disabled')
  })

  it('a contributor decides about the location of the photos they added', async () => {
    const server = serveRecipient('contributor')
    let mine = { files: 1, notRemovable: 0, unchecked: 0, includeLocation: false, sendUncleaned: false }
    server.routes['GET /api/albums/sh1/location'] = () => ({ body: mine })
    server.routes['PATCH /api/shared-albums/sh1'] = ({ body }) => ({ body: (mine = { ...mine, ...(body as object) }) })
    const user = userEvent.setup()
    renderApp('/shared/sh1')
    await user.click(await screen.findByRole('button', { name: 'Location of your photos' }))
    const dialog = screen.getByRole('dialog', { name: 'Location of your photos in “Wedding”' })
    const include = within(dialog).getByRole('checkbox', { name: 'Include location' })
    expect(include).not.toBeChecked()
    await user.click(include)
    await waitFor(() => expect(include).toBeChecked())
    expect(server.find('PATCH', '/api/shared-albums/sh1')[0]!.body).toEqual({ includeLocation: true })
    expect(include).toHaveAccessibleDescription(/Everyone in this album, its owner included/)
  })

  it('says why a file is not downloaded', async () => {
    const server = serveRecipient('viewer')
    server.routes['GET /api/assets/p11/original'] = { status: 403, body: { detail: { code: 'location_not_removable', message: 'x' } } }
    const user = userEvent.setup()
    renderApp('/shared/sh1')
    await user.click(await screen.findByRole('button', { name: 'Open OTHER_11' }))
    await user.click(within(screen.getByRole('dialog', { name: 'OTHER_11' })).getByRole('link', { name: 'Download original' }))
    expect(await screen.findByText(/The location can’t be removed from this file type, so the file isn’t shared/)).toBeInTheDocument()
    expect(server.find('GET', '/api/assets/p11/original')[0]!.headers.range).toBe('bytes=0-0')
  })

  it('leaves an album after a confirmation', async () => {
    const server = serveRecipient('viewer')
    const user = userEvent.setup()
    renderApp('/shared/sh1')
    await user.click(await screen.findByRole('button', { name: 'Leave album' }))
    const confirm = screen.getByRole('dialog', { name: 'Leave “Wedding”?' })
    expect(confirm).toHaveTextContent('Olive can share it with you again.')
    await user.click(within(confirm).getByRole('button', { name: 'Leave album' }))
    await waitFor(() => expect(where().pathname).toBe('/shared'))
    expect(server.find('DELETE', '/api/shared-albums/sh1')).toHaveLength(1)
    expect(await screen.findByText('Nothing shared with you yet')).toBeInTheDocument()
  })

  it('sends the plain album address of a shared album (the share mail) to /shared/:id', async () => {
    serveRecipient('viewer')
    renderApp('/albums/sh1')
    await waitFor(() => expect(where().pathname).toBe('/shared/sh1'))
    expect(await screen.findByRole('heading', { level: 1, name: 'Wedding' })).toBeInTheDocument()
  })

  it('has Shared with me in the navigation', async () => {
    serveRecipient('viewer')
    renderApp('/')
    const nav = await screen.findByRole('navigation', { name: 'Library' })
    expect(await within(nav).findByRole('link', { name: 'Shared with me' })).toHaveAttribute('href', '/shared')
    expect(within(screen.getByRole('navigation', { name: 'Library tabs' })).getByRole('link', { name: 'Shared' })).toBeInTheDocument()
  })
})
