import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { FacetsAnswer } from '../filters/facets'
import { EMPTY_FILTERS } from '../filters/model'
import { picturesShown } from '../grid/firstPictures'
import { mlState, peopleChanged } from '../ml/state'
import { tagsChanged } from '../tags/state'
import { applyParts } from './apply'
import { contextAt, isSouthern, loadNames, namesOf } from './context'
import { read, startAnew, understand } from './understand'
import { understood } from './understood'

const place = (id: string, name: string, customName: string | null = null) => ({ id, name, customName, count: 1 })
const facets = {
  people: [
    { id: 'p1', name: 'Anna', count: 3, coverFaceId: null },
    { id: 'p2', name: null, count: 9, coverFaceId: null },
  ],
  place: {
    countries: [{ ...place('1', 'France'), countryCode: 'FR', regions: [{ ...place('2', 'Normandy', 'The coast'), cities: [place('3', 'Rouen')] }], cities: [] }],
    personal: [{ id: 'x', name: 'Boat house', count: 2 }],
    none: 0,
    unnamed: 0,
  },
  album: [{ id: 'a1', name: 'Goa trip', own: true, count: 4 }],
  tags: [{ id: 't1', name: 'To print', count: 2 }],
} as unknown as FacetsAnswer['facets']

const answer = () => Promise.resolve(new Response(JSON.stringify({ total: 1, facets }), { status: 200, headers: { 'Content-Type': 'application/json' } }))
const send = vi.fn(answer)

beforeEach(() => {
  picturesShown()
  send.mockClear().mockImplementation(answer)
  vi.stubGlobal('fetch', send)
  mlState.forget()
  startAnew()
})
afterEach(() => vi.unstubAllGlobals())

describe('the names', () => {
  it('are those of the people, places, albums and tags, places by both their names', () => {
    expect(namesOf(facets).map((n) => `${n.kind} ${n.id} ${n.name}${n.detail ? ` (${n.detail})` : ''}`)).toEqual([
      'person p1 Anna',
      'place x Boat house',
      'place 1 France',
      'place 2 The coast (France)',
      'place 2 Normandy (France)',
      'place 3 Rouen (The coast, France)',
      'album a1 Goa trip',
      'tag t1 To print',
    ])
  })

  it('are asked for once, again after a change, and gone when the user signs out', async () => {
    await Promise.all([loadNames(), loadNames()])
    await loadNames()
    expect(send).toHaveBeenCalledTimes(1)
    peopleChanged()
    await loadNames()
    expect(send).toHaveBeenCalledTimes(2)
    tagsChanged()
    await loadNames()
    expect(send).toHaveBeenCalledTimes(3)
    expect(contextAt('/').names.length).toBeGreaterThan(0)
    mlState.forget()
    expect(contextAt('/').names).toEqual([])
  })

  it('leave out what a page decides itself or cannot filter by', async () => {
    await loadNames()
    const at = (pathname: string) => [...new Set(contextAt(pathname).names.map((n) => n.kind))].join() + (contextAt(pathname).favorites ? ' favorites' : '')
    expect(at('/')).toBe('person,place,album,tag favorites')
    expect(at('/people')).toBe('person,place,album,tag favorites')
    expect(at('/people/p1')).toBe('place,album,tag')
    expect(at('/places/1')).toBe('person,album,tag')
    expect(at('/albums/a1')).toBe('person,place,tag')
    expect(at('/albums/smart/s')).toBe('person,place,album,tag')
    expect(at('/shared/a1')).toBe('')
    expect(at('/map')).toBe('place,album')
  })

  it('knows the day and the half of the world', () => {
    expect(contextAt('/', new Date(2026, 0, 5, 23, 59)).today).toBe('2026-01-05')
    expect(isSouthern('Australia/Sydney')).toBe(true)
    expect(isSouthern('America/Sao_Paulo')).toBe(true)
    expect(isSouthern('Asia/Kolkata')).toBe(false)
    expect(isSouthern('Europe/Berlin')).toBe(false)
  })
})

describe('applying', () => {
  const parts = (text: string) => read(text, '/').parts

  it('replaces the date, place, album and type that the text names, and keeps the rest', async () => {
    await loadNames()
    const state = { ...EMPTY_FILTERS, years: [2020], onThisDay: '12-20', kinds: ['raw' as const], makes: ['Canon'], places: ['9'], sort: 'size-desc' as const }
    expect(applyParts(state, parts('videos from 2024 in Normandy'))).toEqual({ ...EMPTY_FILTERS, years: [2024], kinds: ['video'], makes: ['Canon'], places: ['2'], sort: 'size-desc' })
    expect(applyParts(state, parts('Goa trip')).albums).toEqual(['a1'])
  })

  it('adds people to those chosen before, to find them together', async () => {
    await loadNames()
    expect(applyParts({ ...EMPTY_FILTERS, personIds: ['p9'] }, parts('Anna'))).toMatchObject({ personIds: ['p9', 'p1'], peopleMatch: 'all' })
    expect(applyParts({ ...EMPTY_FILTERS, personIds: ['p8', 'p9'] }, parts('Anna'))).toMatchObject({ personIds: ['p8', 'p9', 'p1'], peopleMatch: 'any' })
  })
})

describe('tags', () => {
  it('are added to those chosen before, and can be words again', async () => {
    await loadNames()
    const { parts } = read('dogs tagged to print', '/')
    expect(applyParts(EMPTY_FILTERS, parts)).toMatchObject({ tagIds: ['t1'], tagsMatch: 'any' })
    expect(applyParts({ ...EMPTY_FILTERS, tagIds: ['t9'] }, parts)).toMatchObject({ tagIds: ['t9', 't1'], tagsMatch: 'all' })
    const found = (await understand('dogs tagged to print', '/'))!
    expect(found.rest).toBe('dogs')
    found.keep()
    expect(understood.get().back('tag:t1', 'dogs')).toBe('dogs tagged to print')
  })
})

describe('understanding', () => {
  it('is nothing for a description', async () => {
    expect(await understand('birthday cake', '/')).toBeNull()
  })

  it('gives the words back where they were, or before what was typed since', async () => {
    const found = (await understand('Anna at the beach 2024', '/'))!
    expect(found.apply(EMPTY_FILTERS)).toMatchObject({ q: 'at the beach', personIds: ['p1'], years: [2024] })
    found.keep()
    const { back, words } = understood.get()
    expect(words).toEqual(new Map([['person:p1', 'Anna'], ['year:2024', '2024']]))
    expect(back('year:2024', 'at the beach')).toBe('at the beach 2024')
    expect(back('person:p1', 'a boat')).toBe('Anna a boat')
    // They stay text until the box is emptied.
    expect(await understand('Anna 2024', '/')).toBeNull()
    startAnew()
    expect(await understand('Anna 2024', '/')).not.toBeNull()
  })

  it('goes on without names when the server fails', async () => {
    send.mockImplementation(() => Promise.reject(new TypeError('offline')))
    const found = (await understand('Anna 2024', '/'))!
    expect(found.rest).toBe('Anna')
  })
})
