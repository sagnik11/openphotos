import { describe, expect, it } from 'vitest'
import { ApiError } from '../api/http'
import type { Me } from './api'
import type { ServerProbe } from '../upload/api'
import { forgetServer } from './serverSeen'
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
    expect(await bootstrap(fake({ setupStatus: async () => ({ needsSetup: true, setupTokenRequired: false }) }))).toEqual({ status: 'setup', tokenRequired: false })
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

  it('an owner session too old for key status must sign in again', async () => {
    const state = await bootstrap(
      fake({ me: async () => me('owner'), keyState: async () => Promise.reject(new ApiError({ status: 403, code: 'reauth_required' })) }),
    )
    expect(state).toEqual({ status: 'signed-out', notice: 'reauth' })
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
    ] as const)('three requests one after another, not five: %s', async (role, keys) => {
      const { deps, rounds } = held(role)
      const state = bootstrap(deps)
      expect(await rounds()).toEqual([['health'], ['session', 'setup'], [keys, 'me']])
      expect(await state).toMatchObject({ status: 'signed-in', keys: 'ready' })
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
          setupStatus: async () => ({ needsSetup: true, setupTokenRequired: true }),
          session: async () => (asked++, Promise.reject(new ApiError({ status: 503 }))),
        }),
        { sleep: (_, signal) => (waits.push(signal), new Promise((resolve) => signal?.addEventListener('abort', () => resolve()))), onProgress: (p) => seen.push(p) },
      )
      expect(state).toEqual({ status: 'setup', tokenRequired: true })
      const reported = seen.length
      await new Promise((resolve) => setTimeout(resolve))
      expect(waits.every((signal) => signal?.aborted)).toBe(true)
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
      const { state, seen } = await run(fake({ setupStatus: flaky([down(503), down(502)], { needsSetup: false, setupTokenRequired: true }) }))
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
