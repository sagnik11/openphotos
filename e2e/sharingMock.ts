import type { Page, Route } from '@playwright/test'
import { albumOut, PNG, type Mock, type Row } from './libraryMock'

// Album sharing (SHR-5) and ZIP downloads on top of the mocked library (`libraryMock.ts`): the owner's share routes,
// Shared with me, contributors adding photos, download links, a sign-in that makes the session fresh again, and
// `album` events on the live stream. The contract is server/README.md, "Album sharing", "Downloads" and "Live
// updates (shared albums)". Registered after `mockLibrary`, so it sees requests first and passes the rest on.

export type MockShare = {
  id: string
  email: string
  name: string | null
  userId: string | null
  role: 'viewer' | 'contributor'
  includeLocation: boolean
  sendUncleaned: boolean
  status: 'active' | 'pending'
  createdAt: string
  acceptedAt: string | null
  inviteExpiresAt: string | null
}

/** An album someone else shared with the signed-in user, with that owner's photos. */
export type SharedAlbum = { id: string; name: string; ownerName: string; role: 'viewer' | 'contributor'; rows: Row[] }

export type Sharing = {
  /** Accounts on the server by email (a share with one of them is active at once). */
  accounts: Map<string, string>
  /** Shares of the user's own albums, by album id. */
  shares: Map<string, MockShare[]>
  /** Albums shared with the user. */
  sharedWithMe: SharedAlbum[]
  /** False: creating an invite answers 403 reauth_required until the user signs in again. */
  fresh: boolean
  /** POST /shares with this email answers this error. */
  errors: Map<string, { status: number; code: string; retryAfter?: string }>
  /** The user's files whose location cannot be removed, by album id (OP-063). */
  notRemovable: Map<string, number>
  /** The user's own choice in albums shared with them, by album id. */
  ownLocation: Map<string, { includeLocation: boolean; sendUncleaned: boolean }>
  /** Other people's files that are refused (`location_not_removable`), and left out of every ZIP. */
  refused: Set<string>
  /** Whether share mails are configured (`emailSent`). */
  smtp: boolean
  /** Events for the next live-stream connection. */
  events: Array<{ album: string; entity: 'share' | 'album' | 'asset'; id: string; op: 'upsert' | 'delete' }>
  /** Bodies of `POST /api/downloads/links`, in order. */
  links: unknown[]
  /**
   * ZIPs the browser downloaded through a link (its download event; an `<a download>` request does not always pass
   * the route, so the tests count these rather than reading the file).
   */
  zips: Array<{ token: string }>
  invites: number
  /** Bodies of `POST /api/albums/{shared id}/assets` (a contributor adding), in order. */
  contributed: Array<{ albumId: string; assetIds: string[] }>
  /** Called with the rows a contributor added, to show them to the owner in another page. */
  onContributed: ((albumId: string, rows: Row[]) => void) | null
  /** Ends a share from the owner's side (revoke), as another session would. */
  revoke(albumId: string): void
}

const NOW = '2026-12-21T10:00:00Z'
const EXPIRES = '2026-12-28T10:00:00Z'

const json = (route: Route, status: number, body: unknown, headers: Record<string, string> = {}) =>
  route.fulfill({ status, contentType: 'application/json', headers, body: JSON.stringify(body) }).catch(() => {})
const apiError = (route: Route, status: number, code: string, headers: Record<string, string> = {}) =>
  json(route, status, { detail: { code, message: code } }, headers)

function sharedOut(a: SharedAlbum) {
  const cover = a.rows[0]
  return {
    id: a.id,
    name: a.name,
    count: a.rows.length,
    cover: cover ? { assetId: cover.id, thumb: (cover.variants as Record<string, string>).thumb } : null,
    coverAssetId: null,
    createdAt: NOW,
    updatedAt: NOW,
    role: a.role,
    ownerName: a.ownerName,
    sharedWith: null,
    sharedAt: NOW,
  }
}

export async function mockSharing(page: Page, m: Mock, init: Partial<Pick<Sharing, 'fresh' | 'smtp'>> = {}): Promise<Sharing> {
  const s: Sharing = {
    accounts: new Map([['ana@example.com', 'Ana Lima']]),
    shares: new Map(),
    sharedWithMe: [],
    fresh: init.fresh ?? true,
    errors: new Map(),
    notRemovable: new Map(),
    ownLocation: new Map(),
    refused: new Set(),
    smtp: init.smtp ?? false,
    events: [],
    links: [],
    zips: [],
    invites: 0,
    contributed: [],
    onContributed: null,
    revoke(albumId: string) {
      const gone = s.sharedWithMe.find((a) => a.id === albumId)
      s.sharedWithMe = s.sharedWithMe.filter((a) => a.id !== albumId)
      if (gone) s.events.push({ album: albumId, entity: 'share', id: 'x', op: 'delete' })
    },
  }
  let tokens = 0
  page.on('download', (download) => {
    const zip = /^\/api\/downloads\/([^/]+)$/.exec(new URL(download.url()).pathname)
    if (zip) s.zips.push({ token: zip[1]! })
  })
  const own = (id: string) => m.albums.find((a) => a.id === id)
  const withShares = (a: Mock['albums'][number]) => ({ ...albumOut(m, a), role: 'owner', sharedWith: s.shares.get(a.id)?.length ?? 0 })

  // The timeline index and rows of a shared album come from the library mock, which asks here for its rows.
  m.sharedAlbumRows = (albumId) => s.sharedWithMe.find((a) => a.id === albumId)?.rows
  m.sharedRows = () => s.sharedWithMe.flatMap((a) => a.rows)
  await page.route('**/api/**', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const path = url.pathname
    const method = request.method()
    let body: Record<string, unknown> = {}
    try {
      body = (request.postDataJSON() ?? {}) as Record<string, unknown>
    } catch {
      body = {}
    }

    if (path === '/api/auth/sign-in/email' && method === 'POST') {
      s.fresh = true
      return json(route, 200, { redirect: false, token: 'tok', user: { id: 'u1', email: 'm@example.com', name: 'Max' } })
    }
    if (path === '/api/events') {
      const events = s.events.splice(0).map((e) => `event: album\ndata: ${JSON.stringify(e)}\n\n`)
      return route
        .fulfill({
          status: 200,
          headers: { 'content-type': 'text/event-stream', 'cache-control': 'no-cache' },
          body: `retry: 300\n\nid: ${m.seq}\nevent: change\ndata: {"seq":${m.seq}}\n\n${events.join('')}`,
        })
        .catch(() => {})
    }

    // ---- the owner's albums, with how many people each is shared with ----
    if (path === '/api/albums' && method === 'GET') return json(route, 200, m.albums.map(withShares))

    const shares = /^\/api\/albums\/([^/]+)\/shares(?:\/([^/]+))?$/.exec(path)
    if (shares) {
      const albumId = shares[1]!
      if (!own(albumId)) return s.sharedWithMe.some((a) => a.id === albumId) ? apiError(route, 403, 'owner_only') : apiError(route, 404, 'not_found')
      const list = s.shares.get(albumId) ?? []
      s.shares.set(albumId, list)
      if (!shares[2] && method === 'GET') return json(route, 200, list)
      if (!shares[2] && method === 'POST') {
        const email = String(body.email ?? '').trim().toLowerCase()
        const role = body.role === 'contributor' ? 'contributor' : 'viewer'
        const error = s.errors.get(email)
        if (error) return apiError(route, error.status, error.code, error.retryAfter ? { 'Retry-After': error.retryAfter } : {})
        if (!/^[^\s@]+@[^\s@.]+(\.[^\s@.]+)+$/.test(email)) return json(route, 422, { detail: [{ loc: ['body', 'email'], msg: 'bad' }] })
        if (email === 'm@example.com') return apiError(route, 400, 'cannot_share_with_self')
        const name = s.accounts.get(email) ?? null
        if (!name && !s.fresh) return apiError(route, 403, 'reauth_required')
        let share = list.find((x) => x.email === email)
        const created = !share
        if (!share) {
          share = { id: `sh-${albumId}-${list.length + 1}`, email, name, userId: name ? `u-${email}` : null, role, includeLocation: false, sendUncleaned: false, status: name ? 'active' : 'pending', createdAt: NOW, acceptedAt: name ? NOW : null, inviteExpiresAt: name ? null : EXPIRES }
          list.push(share)
        } else share.role = role
        if (typeof body.includeLocation === 'boolean') share.includeLocation = body.includeLocation
        if (typeof body.sendUncleaned === 'boolean') share.sendUncleaned = body.sendUncleaned
        s.events.push({ album: albumId, entity: 'share', id: share.id, op: 'upsert' })
        const invited = share.status === 'pending'
        if (invited) s.invites++
        return json(route, created ? 201 : 200, {
          status: invited ? 'invited' : 'shared',
          share,
          inviteUrl: invited ? `http://127.0.0.1:4173/invite#invite-${s.invites}` : null,
          inviteExpiresAt: invited ? EXPIRES : null,
          emailSent: s.smtp,
        })
      }
      const share = list.find((x) => x.id === shares[2])
      if (!share) return apiError(route, 404, 'not_found')
      if (method === 'PATCH') {
        if (body.role) share.role = body.role === 'contributor' ? 'contributor' : 'viewer'
        if (typeof body.includeLocation === 'boolean') share.includeLocation = body.includeLocation
        if (typeof body.sendUncleaned === 'boolean') share.sendUncleaned = body.sendUncleaned
        return json(route, 200, share)
      }
      if (method === 'DELETE') {
        list.splice(list.indexOf(share), 1)
        s.events.push({ album: albumId, entity: 'share', id: share.id, op: 'delete' })
        return route.fulfill({ status: 204 }).catch(() => {})
      }
    }

    // ---- "Include location": one's own files in an album, and a recipient's choice about them ----
    const location = /^\/api\/(?:albums\/([^/]+)\/location|shared-albums\/([^/]+))$/.exec(path)
    if (location && ((location[1] && method === 'GET') || (location[2] && method === 'PATCH'))) {
      const id = (location[1] ?? location[2])!
      const theirs = s.sharedWithMe.find((a) => a.id === id)
      if (!theirs && (location[2] || !own(id))) return apiError(route, 404, 'not_found')
      const choice = { includeLocation: false, sendUncleaned: false, ...s.ownLocation.get(id), ...body }
      if (method === 'PATCH') s.ownLocation.set(id, choice)
      const files = theirs ? theirs.rows.filter((r) => m.rows.includes(r)).length : own(id)!.members.size
      return json(route, 200, {
        files,
        notRemovable: s.notRemovable.get(id) ?? 0,
        unchecked: 0,
        ...(theirs ? choice : { includeLocation: null, sendUncleaned: null }),
      })
    }

    // ---- Shared with me ----
    if (path === '/api/shared-albums' && method === 'GET') return json(route, 200, s.sharedWithMe.map(sharedOut))
    const leave = /^\/api\/shared-albums\/([^/]+)$/.exec(path)
    if (leave && method === 'DELETE') {
      if (!s.sharedWithMe.some((a) => a.id === leave[1])) return apiError(route, 404, 'not_found')
      s.sharedWithMe = s.sharedWithMe.filter((a) => a.id !== leave[1])
      return route.fulfill({ status: 204 }).catch(() => {})
    }
    const sharedOne = /^\/api\/albums\/([^/]+)(\/assets(?:\/remove)?)?$/.exec(path)
    const shared = sharedOne ? s.sharedWithMe.find((a) => a.id === sharedOne[1]) : undefined
    if (sharedOne && shared) {
      if (!sharedOne[2]) return method === 'GET' ? json(route, 200, sharedOut(shared)) : apiError(route, 403, 'owner_only')
      if (shared.role !== 'contributor') return apiError(route, 403, 'read_only')
      const ids = (body.assetIds as string[]) ?? []
      if (sharedOne[2] === '/assets') {
        s.contributed.push({ albumId: shared.id, assetIds: ids })
        if (!ids.every((id) => m.rows.some((r) => r.id === id))) return apiError(route, 404, 'not_found')
        const mine = m.rows.filter((r) => ids.includes(r.id) && !shared.rows.includes(r))
        shared.rows.push(...mine)
        s.onContributed?.(shared.id, mine)
        return json(route, 200, { count: mine.length })
      }
      const mine = shared.rows.filter((r) => ids.includes(r.id) && m.rows.includes(r))
      shared.rows = shared.rows.filter((r) => !mine.includes(r))
      return json(route, 200, { count: mine.length })
    }
    if (sharedOne && !sharedOne[2] && method === 'GET' && own(sharedOne[1]!)) return json(route, 200, withShares(own(sharedOne[1]!)!))
    if (path === '/api/assets' && url.searchParams.get('album')) {
      const album = s.sharedWithMe.find((a) => a.id === url.searchParams.get('album'))
      if (album) return json(route, 200, { items: album.rows, nextCursor: null, syncToken: String(m.seq) })
    }
    const media = /^\/api\/assets\/([^/]+)\/original$/.exec(path)
    if (media && url.searchParams.get('download') === '1') {
      const row = s.sharedWithMe.flatMap((a) => a.rows).find((r) => r.id === media[1])
      if (row && s.refused.has(row.id)) return apiError(route, 403, 'location_not_removable')
      if (row) {
        return route
          .fulfill({ status: 200, contentType: 'image/png', headers: { 'content-disposition': `attachment; filename="${row.fileName}"` }, body: PNG })
          .catch(() => {})
      }
    }

    // ---- ZIP downloads ----
    if (path === '/api/downloads/links' && method === 'POST') {
      s.links.push(body)
      const albumId = body.albumId as string | undefined
      if (albumId && !own(albumId) && !s.sharedWithMe.some((a) => a.id === albumId)) return apiError(route, 404, 'not_found')
      return json(route, 201, { url: `/api/downloads/zip${++tokens}`, expiresAt: '2026-12-21T10:05:00Z', leftOut: s.refused.size })
    }
    const zip = /^\/api\/downloads\/(zip\d+)$/.exec(path)
    if (zip && method === 'GET') {
      const link = s.links[Number(zip[1]!.slice(3)) - 1] as { albumId?: string; assetIds?: string[] } | undefined
      const name = link?.albumId ? (own(link.albumId)?.name ?? s.sharedWithMe.find((a) => a.id === link.albumId)?.name ?? 'Album') : `OpenPhotos (${link?.assetIds?.length ?? 0})`
      return route
        .fulfill({
          status: 200,
          contentType: 'application/zip',
          headers: { 'content-disposition': `attachment; filename="${name}.zip"`, 'cache-control': 'no-store' },
          // An empty archive (end of central directory only); the tests count downloads, not bytes.
          body: Buffer.from([0x50, 0x4b, 0x05, 0x06, ...new Array(18).fill(0)]),
        })
        .catch(() => {})
    }
    return route.fallback()
  })
  return s
}
