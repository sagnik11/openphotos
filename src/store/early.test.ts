import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { onApiEvent } from '../api/http'
import { askEarly, forgetEarly, startFilter, takeEarly, TAKE_WITHIN_MS } from './early'

const photos = { pathname: '/', search: '' }
const all = startFilter(photos)!

let signals: AbortSignal[] = []
let status = 200
beforeEach(() => {
  signals = []
  status = 200
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (_, init) => {
    signals.push(init!.signal!)
    return new Response('{"items":[],"nextCursor":null,"syncToken":"7"}', { status })
  })
})
afterEach(() => {
  forgetEarly()
  vi.useRealTimers()
  vi.restoreAllMocks()
})

const ended = () => signals.map((signal) => signal.aborted)

describe('startFilter', () => {
  it('is the list of Photos and Favorites, with the filters of the address', () => {
    expect(all).toMatchObject({ favorite: false, sort: 'taken-desc' })
    expect(startFilter({ pathname: '/favorites', search: '?q=goa&y=2024&sort=name-asc' })).toMatchObject({
      favorite: true,
      q: 'goa',
      years: [2024],
      sort: 'name-asc',
    })
    expect(startFilter({ pathname: '/', search: '?sort=album' })).toMatchObject({ sort: 'taken-desc' })
  })

  it.each(['/albums', '/albums/a1', '/trash', '/map', '/sign-in', '/setup/storage', '/admin/keys'])('is null for %s', (pathname) => {
    expect(startFilter({ pathname, search: '' })).toBeNull()
    expect(askEarly('u1', { pathname, search: '' })).toBeNull()
    expect(signals).toHaveLength(0)
  })
})

describe('early answers', () => {
  it('are there for the same user and list, once, and only after `keep`', async () => {
    const early = askEarly('u1', photos)!
    expect(signals).toHaveLength(2)
    expect(takeEarly('u1', all)).toBeNull()
    early.keep()
    const answers = takeEarly('u1', all)!
    expect((await answers.rows).syncToken).toBe('7')
    expect(await answers.index).toMatchObject({ status: 200 })
    expect(takeEarly('u1', all)).toBeNull()
    expect(ended()).toEqual([false, false])
  })

  it.each([
    ['another user', 'u2', all],
    ['another list', 'u1', { ...all, favorite: true }],
  ])('are dropped for %s', (_, user, filter) => {
    askEarly('u1', photos)!.keep()
    expect(takeEarly(user, filter)).toBeNull()
    expect(ended()).toEqual([true, true])
    expect(takeEarly('u1', all)).toBeNull()
  })

  it('are gone when they are dropped, replaced, forgotten or left lying', () => {
    vi.useFakeTimers()
    askEarly('u1', photos)!.drop()
    expect(ended()).toEqual([true, true])
    askEarly('u1', photos)!.keep()
    askEarly('u1', photos)!.keep()
    expect(ended()).toEqual([true, true, true, true, false, false])
    forgetEarly()
    expect(ended().every(Boolean)).toBe(true)
    askEarly('u1', photos)!.keep()
    vi.advanceTimersByTime(TAKE_WITHIN_MS)
    expect(ended().every(Boolean)).toBe(true)
    expect(takeEarly('u1', all)).toBeNull()
  })

  it('that were taken do not end later ones', () => {
    vi.useFakeTimers()
    askEarly('u1', photos)!.keep()
    takeEarly('u1', all)
    vi.advanceTimersByTime(TAKE_WITHIN_MS - 1)
    askEarly('u1', photos)!.keep()
    vi.advanceTimersByTime(1)
    expect(takeEarly('u1', all)).not.toBeNull()
    expect(ended()).toEqual([false, false, false, false])
  })

  it('say nothing about the session when they are refused', async () => {
    const heard = vi.fn()
    const off = onApiEvent(heard)
    status = 401
    askEarly('u1', photos)!.keep()
    const answers = takeEarly('u1', all)!
    await expect(answers.index).rejects.toMatchObject({ status: 401 })
    await expect(answers.rows).rejects.toMatchObject({ status: 401 })
    expect(heard).not.toHaveBeenCalled()
    off()
  })
})
