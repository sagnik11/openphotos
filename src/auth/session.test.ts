import { describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api/http'
import type { Me } from './api'
import type { ServerProbe } from '../upload/api'
import { forgetServer, rememberServer } from './serverSeen'
import { bootstrap, type Bootstrap, type StartProgress } from './session'

const me = (role: Me['role']): Me => ({ id: 'u', email: 'a@b.c', displayName: 'A', role, libraryId: 'l', createdAt: '' })

const fake = (overrides: Partial<Bootstrap> = {}): Bootstrap => ({
  probe: async () => ({ kind: 'ok' }),
  setupStatus: async () => ({ needsSetup: false, setupTokenRequired: true }),
  session: async () => ({ user: { id: 'u' } }),
  me: async () => me('member'),
  keyState: async () => ({ status: 'ready', keyFile: null }),
  keysReady: async () => true,
  ...overrides,
})

describe('bootstrap', () => {
  it('no server: local mode, and nothing else is asked', async () => {
    const asked: string[] = []
    const state = await bootstrap(
      fake({
        probe: async () => ({ kind: 'none' }),
        setupStatus: async () => (asked.push('setup'), { needsSetup: false, setupTokenRequired: false }),
        session: async () => (asked.push('session'), null),
      }),
    )
    expect(state).toEqual({ status: 'local' })
    expect(asked).toEqual([])
  })

  it('never opens the browser-only library where this browser has used a server', async () => {
    const sleep = async () => {}
    const page = fake({ probe: async () => ({ kind: 'none' }) }) // a web page or a 404 where the server was
    await bootstrap(fake())
    expect(await bootstrap(page, { sleep })).toEqual({ status: 'unreachable', step: 'connect', gone: true })
    forgetServer()
    expect(await bootstrap(page, { sleep })).toEqual({ status: 'local' })
  })

  it('a server that is starting after all is not called gone', async () => {
    await bootstrap(fake())
    const answers: ServerProbe[] = [{ kind: 'none' }]
    const probe = async (): Promise<ServerProbe> => answers.shift() ?? { kind: 'starting', retryAfterMs: 60_000 }
    expect(await bootstrap(fake({ probe }), { sleep: async () => {} })).toEqual({ status: 'unreachable', step: 'connect', starting: true })
    forgetServer()
  })

  it('a server refusing to run is its own state', async () => {
    expect(await bootstrap(fake({ probe: async () => ({ kind: 'key_error', message: 'key missing' }) }))).toEqual({ status: 'key_error', message: 'key missing' })
  })

  it('first run: setup mode, with whether a token is needed', async () => {
    expect(await bootstrap(fake({ session: async () => null, setupStatus: async () => ({ needsSetup: true, setupTokenRequired: false }) }))).toEqual({ status: 'setup', tokenRequired: false })
  })

  it('no session: signed out', async () => {
    expect(await bootstrap(fake({ session: async () => null }))).toEqual({ status: 'signed-out' })
  })

  it('a session that /api/me refuses is an expired one', async () => {
    const state = await bootstrap(fake({ me: async () => Promise.reject(new ApiError({ status: 401, code: 'unauthenticated' })) }))
    expect(state).toEqual({ status: 'signed-out', notice: 'expired' })
  })

  it('a member with keys not ready waits for the owner', async () => {
    const state = await bootstrap(fake({ keysReady: async () => Promise.reject(new ApiError({ status: 409, code: 'setup_incomplete' })) }))
    expect(state).toMatchObject({ status: 'signed-in', keys: 'owner_pending' })
  })

  it('an owner learns the key state from /api/admin/keys/state', async () => {
    const owner = fake({
      me: async () => me('owner'),
      keyState: async () => ({ status: 'kit_unconfirmed', keyFile: '/keys/k' }),
    })
    expect(await bootstrap(owner)).toMatchObject({ status: 'signed-in', keys: 'kit_unconfirmed', keyFile: '/keys/k' })
    expect(await bootstrap({ ...owner, keyState: async () => ({ status: 'setup_required', keyFile: null }) })).toMatchObject({
      keys: 'setup_required',
    })
    expect(await bootstrap(fake({ me: async () => me('owner') }))).toMatchObject({ keys: 'ready' })
  })

  describe('an owner who signed in too long ago to read the key state', () => {
    const refused = async () => Promise.reject(new ApiError({ status: 403, code: 'reauth_required' }))
    const notReady = async () => Promise.reject(new ApiError({ status: 409, code: 'setup_incomplete' }))
    const signedIn = (hoursAgo: number) => async () => ({ user: { id: 'u', role: 'owner' }, session: { createdAt: new Date(Date.now() - hoursAgo * 3_600_000) } })

    // The clock of this device only decides what is asked first.
    it.each([
      ['as the session says', signedIn(13)],
      ['although the session looks recent', signedIn(1)],
      ['of a session that does not say', async () => ({ user: { id: 'u' } })],
    ])('opens the library when the keys are ready (%s)', async (_, session) => {
      const owner = fake({ session, me: async () => me('owner'), keyState: refused })
      expect(await bootstrap(owner)).toEqual({ status: 'signed-in', user: me('owner'), keys: 'ready' })
      expect(await bootstrap({ ...owner, keysReady: notReady })).toEqual({ status: 'signed-out', notice: 'reauth' })
      expect(await bootstrap({ ...owner, keysReady: async () => Promise.reject(new ApiError({ status: 401 })) })).toEqual({ status: 'signed-out', notice: 'expired' })
      expect(await bootstrap({ ...owner, keysReady: async () => Promise.reject(new ApiError({ status: 500 })) })).toMatchObject({ status: 'unreachable', step: 'library' })
    })

    it('is told about an unconfirmed kit when the session is recent after all', async () => {
      const keyState = async () => ({ status: 'kit_unconfirmed', keyFile: '/keys/k' }) as const
      const state = await bootstrap(fake({ session: signedIn(13), me: async () => me('owner'), keysReady: notReady, keyState }))
      expect(state).toMatchObject({ status: 'signed-in', keys: 'kit_unconfirmed', keyFile: '/keys/k' })
    })
  })

  describe('the list that is asked for before the user is let in', () => {
    const at = { pathname: '/', search: '' }
    const refuse = (status: number, code: string) => async () => Promise.reject(new ApiError({ status, code }))
    const run = async (overrides: Partial<Bootstrap>, signal?: AbortSignal) => {
      const early = { keep: vi.fn(), drop: vi.fn() }
      const library = vi.fn(() => early)
      const state = await bootstrap(fake({ library, ...overrides }), { at, signal })
      return { state, library, kept: early.keep.mock.calls.length, dropped: early.drop.mock.calls.length }
    }

    it.each<[string, Partial<Bootstrap>]>([
      ['a member', {}],
      ['the owner', { me: async () => me('owner') }],
      ['an owner who signed in long ago', { me: async () => me('owner'), keyState: refuse(403, 'reauth_required') }],
    ])('%s who may open the library gets it', async (_, overrides) => {
      const { library, kept, dropped } = await run(overrides)
      expect(library.mock.calls).toEqual([['u', at]])
      expect([kept, dropped]).toEqual([1, 0])
    })

    it('is asked for while /api/me and the keys are on their way', async () => {
      const order: string[] = []
      const later = <T,>(name: string, value: T) => async () => {
        await new Promise((resolve) => setTimeout(resolve))
        order.push(name)
        return value
      }
      await run({ library: () => (order.push('library'), null), me: later('me', me('member')), keysReady: later('keys', true as const) })
      expect(order[0]).toBe('library')
      expect(order).toHaveLength(3)
    })

    it.each<[string, Partial<Bootstrap>]>([
      ['the session turns out to be invalid', { me: refuse(401, 'unauthenticated') }],
      ['another account is signed in', { me: async () => ({ ...me('member'), id: 'someone-else' }) }],
      ['the owner has yet to finish setup', { keysReady: refuse(409, 'setup_incomplete') }],
      ['the keys are not set up', { me: async () => me('owner'), keyState: async () => ({ status: 'setup_required', keyFile: null }) }],
      ['the recovery kit is not confirmed', { me: async () => me('owner'), keyState: async () => ({ status: 'kit_unconfirmed', keyFile: null }) }],
      ['the owner has to sign in again', { me: async () => me('owner'), keyState: refuse(403, 'reauth_required'), keysReady: refuse(409, 'setup_incomplete') }],
      ['the server fails', { me: refuse(500, 'internal') }],
    ])('is dropped when %s', async (_, overrides) => {
      const { kept, dropped } = await run(overrides)
      expect([kept, dropped]).toEqual([0, 1])
    })

    it('is dropped as soon as a newer run takes over, even if /api/me never answers', async () => {
      const newer = new AbortController()
      const { kept, dropped } = await run({ me: async () => (newer.abort(), me('member')) }, newer.signal)
      expect([kept, dropped]).toEqual([0, 1])

      const early = { keep: vi.fn(), drop: vi.fn() }
      const other = new AbortController()
      void bootstrap(fake({ library: () => early, me: () => new Promise(() => {}) }), { at, signal: other.signal })
      await new Promise((resolve) => setTimeout(resolve))
      expect(early.drop).not.toHaveBeenCalled()
      other.abort()
      expect(early.drop).toHaveBeenCalledTimes(1)
    })

    it('is not asked for without a session', async () => {
      const { library } = await run({ session: async () => null })
      expect(library).not.toHaveBeenCalled()
    })
  })

  describe('how long the start takes', () => {
    /** Requests that answer only when told to, so that what runs at the same time can be seen. */
    const held = (role: Me['role'], sessionRole: string | undefined = role) => {
      const waiting = new Map<string, () => void>()
      const asked: string[] = []
      const hold = <T,>(name: string, value: T) => () =>
        new Promise<T>((resolve) => {
          asked.push(name)
          waiting.set(name, () => resolve(value))
        })
      const deps: Bootstrap = {
        probe: hold('health', { kind: 'ok' } as ServerProbe),
        setupStatus: hold('setup', { needsSetup: false, setupTokenRequired: true }),
        session: hold('session', { user: { id: 'u', role: sessionRole } }),
        me: hold('me', me(role)),
        keyState: hold('keyState', { status: 'ready', keyFile: null }),
        keysReady: hold('keysReady', true as const),
      }
      /** Answers everything that waits, round after round, and tells what each round had. */
      const rounds = async () => {
        const seen: string[][] = []
        for (;;) {
          await new Promise((resolve) => setTimeout(resolve))
          if (waiting.size === 0) return seen
          seen.push([...waiting.keys()].sort())
          const answers = [...waiting.values()]
          waiting.clear()
          for (const answer of answers) answer()
        }
      }
      return { deps, asked, rounds }
    }

    it.each([
      ['owner', 'keyState'],
      ['admin', 'keysReady'],
      ['member', 'keysReady'],
    ] as const)('two rounds of requests, three on the first visit: %s', async (role, keys) => {
      const first = held(role)
      const visit = bootstrap(first.deps)
      expect(await first.rounds()).toEqual([['health'], ['session'], [keys, 'me']])
      expect(await visit).toMatchObject({ status: 'signed-in', keys: 'ready' })

      const { deps, rounds } = held(role) // the server is known now
      const state = bootstrap(deps)
      expect(await rounds()).toEqual([['health', 'session'], [keys, 'me']])
      expect(await state).toMatchObject({ status: 'signed-in', keys: 'ready' })
    })

    it('asks about first-run setup only when nobody is signed in', async () => {
      rememberServer()
      const { deps, rounds } = held('member')
      const state = bootstrap({ ...deps, session: async () => null })
      expect(await rounds()).toEqual([['health'], ['setup']])
      expect(await state).toEqual({ status: 'signed-out' })
    })

    it.each<[string, ServerProbe, object]>([
      ['refuses to run', { kind: 'key_error', message: 'key missing' }, { status: 'key_error', message: 'key missing' }],
      ['is gone', { kind: 'none' }, { status: 'unreachable', step: 'connect', gone: true }],
      ['does not answer', { kind: 'unreachable' }, { status: 'unreachable', step: 'connect' }],
      ['never finishes starting', { kind: 'starting', retryAfterMs: 60_000 }, { status: 'unreachable', step: 'connect', starting: true }],
    ])('an early session opens nothing when the server %s', async (_, probe, outcome) => {
      rememberServer()
      const session = vi.fn(async () => ({ user: { id: 'u', role: 'owner' } }))
      const library = vi.fn(() => null)
      const asked = vi.fn(async () => me('owner'))
      const state = await bootstrap(fake({ probe: async () => probe, session, library, me: asked }), { at: { pathname: '/', search: '' }, sleep: async () => {} })
      expect(state).toEqual(outcome)
      expect(session).toHaveBeenCalledTimes(1)
      expect(library).not.toHaveBeenCalled()
      expect(asked).not.toHaveBeenCalled()
    })

    it('an early question that failed is asked again once the server is up, without a wait', async () => {
      rememberServer()
      const session = vi.fn<Bootstrap['session']>(async () => ({ user: { id: 'u' } })).mockRejectedValueOnce(new ApiError({ status: 503 }))
      const sleep = vi.fn(async () => {})
      expect(await bootstrap(fake({ session }), { sleep })).toMatchObject({ status: 'signed-in' })
      expect(session).toHaveBeenCalledTimes(2)
      expect(sleep).not.toHaveBeenCalled()
    })

    it('no longer for an owner who signed in long ago, who is asked only what may be answered', async () => {
      const { deps, asked, rounds } = held('owner')
      const createdAt = new Date(Date.now() - 13 * 3_600_000).toISOString()
      const state = bootstrap({ ...deps, session: async () => (asked.push('session'), { user: { id: 'u', role: 'owner' }, session: { createdAt } }) })
      expect(await rounds()).toEqual([['health'], ['keysReady', 'me']])
      expect(await state).toMatchObject({ status: 'signed-in', keys: 'ready' })
      expect(asked).not.toContain('keyState')
    })

    it.each([
      ['a role that changed', 'member'],
      ['a session that names none', undefined],
    ])('/api/me has the last word on %s', async (_, sessionRole) => {
      const { deps, asked, rounds } = held('owner')
      const state = bootstrap({ ...deps, session: async () => ({ user: { id: 'u', role: sessionRole } }), keyState: async () => (asked.push('keyState'), { status: 'setup_required', keyFile: null }) })
      await rounds()
      expect(await state).toMatchObject({ status: 'signed-in', keys: 'setup_required' })
      expect(asked).toContain('keyState')
    })

    it('ends the other requests once the answer is known', async () => {
      const waits: (AbortSignal | undefined)[] = []
      let asked = 0
      const seen: StartProgress[] = []
      const state = await bootstrap(
        fake({
          session: async () => ({ user: { id: 'u', role: 'member' } }),
          me: async () => (await new Promise((resolve) => setTimeout(resolve)), Promise.reject(new ApiError({ status: 401 }))),
          keysReady: async () => (asked++, Promise.reject(new ApiError({ status: 503 }))),
        }),
        { sleep: (_, signal) => (waits.push(signal), new Promise((resolve) => signal?.addEventListener('abort', () => resolve()))), onProgress: (p) => seen.push(p) },
      )
      expect(state).toEqual({ status: 'signed-out', notice: 'expired' })
      const reported = seen.length
      await new Promise((resolve) => setTimeout(resolve))
      expect(waits.map((signal) => signal?.aborted)).toEqual([true])
      expect(asked).toBe(1)
      expect(seen).toHaveLength(reported)
    })
  })

  describe('a server that does not answer', () => {
    const down = (status: number, extra = {}) => new ApiError({ status, ...extra })
    /** Fails with each error in turn, then answers. */
    const flaky = <T,>(errors: ApiError[], value: T) => {
      const left = [...errors]
      return async () => {
        const next = left.shift()
        if (next) throw next
        return value
      }
    }
    const run = async (deps: Bootstrap) => {
      const waits: number[] = []
      const seen: StartProgress[] = []
      const state = await bootstrap(deps, { onProgress: (p) => seen.push(p), sleep: async (ms) => void waits.push(ms) })
      return { state, waits, seen }
    }

    it('names each step as it runs', async () => {
      const { seen } = await run(fake())
      expect([...new Set(seen.map((p) => p.step))]).toEqual(['connect', 'session', 'library'])
      expect(seen.every((p) => p.trouble === null)).toBe(true)
    })

    it('keeps asking while the server is starting, as long as it asks to wait', async () => {
      const answers: ServerProbe[] = [{ kind: 'starting', retryAfterMs: 5000 }, { kind: 'starting' }, { kind: 'ok' }]
      const { state, waits, seen } = await run(fake({ probe: async () => answers.shift()! }))
      expect(state).toMatchObject({ status: 'signed-in' })
      expect(waits).toEqual([5000, 2000])
      expect(seen).toContainEqual({ step: 'connect', trouble: 'starting' })
    })

    it('retries a later step too: the services start one by one', async () => {
      const { state, seen } = await run(fake({ session: flaky([down(503), down(502)], { user: { id: 'u' } }) }))
      expect(state).toMatchObject({ status: 'signed-in' })
      expect(seen).toContainEqual({ step: 'session', trouble: 'starting' })
    })

    it('gives up after a few minutes and says at which step', async () => {
      const { state, waits } = await run(fake({ me: async () => Promise.reject(down(503, { retryAfterMs: 60_000 })) }))
      expect(state).toEqual({ status: 'unreachable', step: 'library', starting: true })
      expect(Math.max(...waits)).toBe(10_000)
      expect(waits.length).toBeGreaterThan(20)
      expect(waits.length).toBeLessThan(25)
    })

    it('gives up soon when nothing answers at all, and never takes that for "no server"', async () => {
      const { state, waits } = await run(fake({ probe: async () => ({ kind: 'unreachable' }) }))
      expect(state).toEqual({ status: 'unreachable', step: 'connect' })
      expect(waits.length).toBe(2)
    })

    it('does not repeat a request the server itself refused', async () => {
      const { state, waits } = await run(fake({ me: async () => Promise.reject(down(503, { code: 'key_missing', message: 'No key.' })) }))
      expect(state).toEqual({ status: 'unreachable', step: 'library', message: 'No key.' })
      expect(waits).toEqual([])
    })

    it('stops when the page is gone', async () => {
      const gone = new AbortController()
      let asked = 0
      const probe = async (): Promise<ServerProbe> => {
        asked++
        gone.abort()
        return { kind: 'starting' }
      }
      await bootstrap(fake({ probe }), { signal: gone.signal })
      expect(asked).toBe(1)
    })
  })
})
