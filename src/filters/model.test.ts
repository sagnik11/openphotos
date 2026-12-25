import { describe, expect, it } from 'vitest'
import { filterBody } from '../timeline/indexLoader'
import {
  activeFilterCount,
  chipsOf,
  clearAll,
  clearFacet,
  COLLAPSE_AFTER,
  EMPTY_FILTERS,
  facetCount,
  fileTypeLabel,
  isDateSort,
  isValidDate,
  isValidDayOfYear,
  nextDay,
  parseFilters,
  toServerFilter,
  toggleValue,
  todayDayOfYear,
  writeFilters,
  type FilterState,
} from './model'

const parse = (query: string) => parseFilters(new URLSearchParams(query))

const full: FilterState = {
  q: 'beach, sunset',
  years: [2023, 2024],
  months: ['2022-06', '2022-07'],
  from: '2021-01-01',
  to: '2021-12-31',
  onThisDay: '02-29',
  kinds: ['video', 'raw'],
  makes: ['Canon'],
  models: ['EOS R5', 'Model, with a comma'],
  lenses: ['', 'RF24-70mm F2.8'],
  places: ['018f0000-0000-7000-8000-0000000000b1', '1271157', 'none'],
  location: 'without',
  fileTypes: ['image/heic', 'image/x-canon-cr2'],
  orientations: ['portrait', 'panorama'],
  uploadedBy: ['018f0000-0000-7000-8000-0000000000a2'],
  albums: ['0194a000-0000-7000-8000-000000000001'],
  personIds: ['018f0000-0000-7000-8000-0000000000c1', '018f0000-0000-7000-8000-0000000000c2'],
  peopleMatch: 'all',
  tagIds: ['018f0000-0000-7000-8000-0000000000d1', '018f0000-0000-7000-8000-0000000000d2'],
  tagsMatch: 'all',
  sort: 'size-desc',
}

describe('URL encoding', () => {
  it('round-trips every field, a comma in a camera name and an empty lens included', () => {
    const params = writeFilters(new URLSearchParams(), full)
    const back = parse(params.toString())
    expect(back.invalid).toBe(false)
    expect(back.state).toEqual({
      ...full,
      years: [2024, 2023],
      months: ['2022-07', '2022-06'],
      kinds: ['video', 'raw'],
      models: ['EOS R5', 'Model, with a comma'],
      orientations: ['portrait', 'panorama'],
    })
  })

  it('writes short, canonical parameters (section 6), so the same filter is the same URL', () => {
    const a = writeFilters(new URLSearchParams(), { ...EMPTY_FILTERS, years: [2023, 2024], kinds: ['raw', 'video'], sort: 'taken-asc' })
    const b = writeFilters(new URLSearchParams(), { ...EMPTY_FILTERS, years: [2024, 2023], kinds: ['video', 'raw'], sort: 'taken-asc' })
    expect(a.toString()).toBe('y=2024%2C2023&type=video%2Craw&sort=taken-asc')
    expect(b.toString()).toBe(a.toString())
  })

  it('leaves other parameters alone and drops the default sort', () => {
    const params = writeFilters(new URLSearchParams('open=abc&y=2020&sort=name-asc'), { ...EMPTY_FILTERS, kinds: ['photo'] })
    expect(params.get('open')).toBe('abc')
    expect(params.has('y')).toBe(false)
    expect(params.has('sort')).toBe(false)
    expect(params.get('type')).toBe('photo')
  })

  it('the empty filter is no parameters at all', () => {
    expect(writeFilters(new URLSearchParams(), EMPTY_FILTERS).toString()).toBe('')
    expect(parse('')).toEqual({ state: EMPTY_FILTERS, invalid: false })
  })

  it('reads comma lists and repeated parameters, ignoring unknown ones', () => {
    const { state, invalid } = parse('y=2024,2023&m=2024-06&m=2024-07&type=photo&type=video&cam=A&cam=B&loc=yes&utm=x')
    expect(invalid).toBe(false)
    expect(state.years).toEqual([2024, 2023])
    expect(state.months).toEqual(['2024-06', '2024-07'])
    expect(state.kinds).toEqual(['photo', 'video'])
    expect(state.models).toEqual(['A', 'B'])
    expect(state.location).toBe('with')
  })

  it.each([
    ['y=abc', { years: [] }],
    ['y=0', { years: [] }],
    ['y=99999', { years: [] }],
    ['m=2024-13', { months: [] }],
    ['m=2024-6', { months: [] }],
    ['from=2024-02-30', { from: null }],
    ['to=yesterday', { to: null }],
    ['from=2024-05-01&to=2024-04-01', { from: null, to: null }],
    ['otd=02-30', { onThisDay: null }],
    ['otd=13-01', { onThisDay: null }],
    ['type=photo,live', { kinds: ['photo'] }],
    ['orient=diagonal', { orientations: [] }],
    ['loc=maybe', { location: null }],
    ['place=1271157,Goa', { places: ['1271157'] }],
    ['place=0123', { places: [] }],
    ['ft=not a mime', { fileTypes: [] }],
    ['by=alice', { uploadedBy: [] }],
    ['sort=random', { sort: 'taken-desc' }],
  ])('drops an invalid value and says so: %s', (query, expected) => {
    const { state, invalid } = parse(query)
    expect(invalid).toBe(true)
    expect(state).toMatchObject(expected)
  })

  it('keeps the valid values next to an invalid one', () => {
    const { state, invalid } = parse('y=2024,nope&type=video')
    expect(invalid).toBe(true)
    expect(state.years).toEqual([2024])
    expect(state.kinds).toEqual(['video'])
  })

  it('caps lists at the server limit and the search text at 200 characters', () => {
    const many = Array.from({ length: 120 }, (_, i) => String(1900 + i)).join(',')
    const { state, invalid } = parse(`y=${many}&q=${'x'.repeat(250)}`)
    expect(invalid).toBe(true)
    expect(state.years).toHaveLength(100)
    expect(state.q).toHaveLength(200)
  })

  it('reads a MIME type case-insensitively and drops duplicates', () => {
    expect(parse('ft=IMAGE/HEIC&ft=image/heic').state.fileTypes).toEqual(['image/heic'])
    expect(parse('y=2024,2024').state.years).toEqual([2024])
  })
})

describe('the server filter', () => {
  it('maps the state to the shared filter: the inclusive end date becomes the exclusive takenTo', () => {
    expect(toServerFilter(full)).toEqual({
      years: [2024, 2023],
      months: ['2022-07', '2022-06'],
      takenFrom: '2021-01-01',
      takenTo: '2022-01-01',
      onThisDay: '02-29',
      kinds: ['video', 'raw'],
      cameraMakes: ['Canon'],
      cameraModels: ['EOS R5', 'Model, with a comma'],
      lenses: ['', 'RF24-70mm F2.8'],
      personIds: ['018f0000-0000-7000-8000-0000000000c1', '018f0000-0000-7000-8000-0000000000c2'],
      peopleMatch: 'all',
      tagIds: ['018f0000-0000-7000-8000-0000000000d1', '018f0000-0000-7000-8000-0000000000d2'],
      tagsMatch: 'all',
      placeIds: ['018f0000-0000-7000-8000-0000000000b1', '1271157', 'none'],
      hasLocation: false,
      fileTypes: ['image/heic', 'image/x-canon-cr2'],
      orientations: ['portrait', 'panorama'],
      uploadedBy: ['018f0000-0000-7000-8000-0000000000a2'],
      albumIds: ['0194a000-0000-7000-8000-000000000001'],
    })
    expect(toServerFilter(EMPTY_FILTERS)).toEqual({})
  })

  it('the request body has only what is set; the index takes the sort, the facets do not', () => {
    const filter = { ...toServerFilter({ ...EMPTY_FILTERS, kinds: ['photo'], location: 'with' }), favorite: true, albumId: null, q: ' x ', sort: 'name-asc' as const }
    expect(filterBody(filter)).toEqual({ favorite: true, q: 'x', kinds: ['photo'], hasLocation: true, sort: 'name-asc' })
    expect(filterBody(filter, { sort: false })).toEqual({ favorite: true, q: 'x', kinds: ['photo'], hasLocation: true })
    expect(filterBody({ sort: 'taken-desc' })).toEqual({})
    expect(filterBody({ lenses: [''] })).toEqual({ lenses: [''] })
  })

  it('nextDay crosses months, years and leap days', () => {
    expect(nextDay('2024-02-28')).toBe('2024-02-29')
    expect(nextDay('2023-02-28')).toBe('2023-03-01')
    expect(nextDay('2024-12-31')).toBe('2025-01-01')
    expect(nextDay('0099-12-31')).toBe('0100-01-01')
  })

  it('validates dates and days of the year', () => {
    expect(isValidDate('2024-02-29')).toBe(true)
    expect(isValidDate('2023-02-29')).toBe(false)
    expect(isValidDate('1900-02-29')).toBe(false)
    expect(isValidDate('2000-02-29')).toBe(true)
    expect(isValidDayOfYear('02-29')).toBe(true)
    expect(isValidDayOfYear('04-31')).toBe(false)
  })
})

describe('people', () => {
  const one = '018f0000-0000-7000-8000-0000000000c1'

  it('asks for all of them together only when there is more than one', () => {
    expect(toServerFilter({ ...EMPTY_FILTERS, personIds: [one], peopleMatch: 'all' })).toEqual({ personIds: [one] })
    expect(toServerFilter({ ...EMPTY_FILTERS, personIds: full.personIds })).toEqual({ personIds: full.personIds })
  })

  it('takes ids from the address and nothing else', () => {
    expect(parse(`person=${one}`)).toMatchObject({ state: { personIds: [one], peopleMatch: 'any' }, invalid: false })
    expect(parse('person=Mina')).toMatchObject({ state: { personIds: [] }, invalid: true })
  })
})

describe('tags', () => {
  const [one] = full.tagIds as [string]

  it('asks for all of them only when there is more than one', () => {
    expect(toServerFilter({ ...EMPTY_FILTERS, tagIds: [one], tagsMatch: 'all' })).toEqual({ tagIds: [one] })
    expect(filterBody({ tagIds: full.tagIds, tagsMatch: 'all' })).toEqual({ tagIds: full.tagIds, tagsMatch: 'all' })
    expect(filterBody({ tagIds: [], tagsMatch: 'all' })).toEqual({})
  })

  it('takes ids from the address and nothing else, and has a chip for each', () => {
    expect(parse(`tag=${one}`)).toMatchObject({ state: { tagIds: [one], tagsMatch: 'any' }, invalid: false })
    expect(parse(`tag=${one.toUpperCase()}`).state.tagIds).toEqual([one])
    expect(parse('tag=Beach')).toMatchObject({ state: { tagIds: [] }, invalid: true })
    const [chip] = chipsOf({ ...EMPTY_FILTERS, tagIds: [one] })
    expect(chip).toMatchObject({ key: `tag:${one}`, facet: 'tags' })
    expect(chip!.remove(full).tagIds).toEqual(full.tagIds.slice(1))
    expect(clearFacet(full, 'tags')).toMatchObject({ tagIds: [], tagsMatch: 'any', personIds: full.personIds })
  })
})

describe('the filter model', () => {
  it('counts what is chosen per facet and in all', () => {
    expect(facetCount(full, 'date')).toBe(2 + 2 + 1 + 1)
    expect(facetCount(full, 'camera')).toBe(3)
    expect(facetCount(full, 'location')).toBe(1)
    expect(activeFilterCount(full)).toBe(6 + 2 + 3 + 2 + 3 + 1 + 2 + 2 + 1 + 1 + 1 + 2 + 2)
    expect(activeFilterCount(EMPTY_FILTERS)).toBe(0)
  })

  it('clears one facet, or everything but the sort', () => {
    expect(clearFacet(full, 'date')).toMatchObject({ years: [], months: [], from: null, to: null, onThisDay: null, kinds: ['video', 'raw'] })
    expect(clearAll(full)).toEqual({ ...EMPTY_FILTERS, sort: 'size-desc' })
  })

  it('toggles a value', () => {
    expect(toggleValue(['a'], 'b')).toEqual(['a', 'b'])
    expect(toggleValue(['a', 'b'], 'a')).toEqual(['b'])
  })

  it('makes a chip per value, the search first, and removing a chip removes just that value', () => {
    const state: FilterState = { ...EMPTY_FILTERS, q: 'sea', kinds: ['photo', 'video'], years: [2024], location: 'with' }
    const chips = chipsOf(state)
    expect(chips.map((c) => c.key)).toEqual(['q', 'year:2024', 'kind:photo', 'kind:video', 'location:with'])
    const video = chips.find((c) => c.key === 'kind:video')!
    expect(video.remove(state).kinds).toEqual(['photo'])
    expect(chips[0]!.remove(state).q).toBe('')
  })

  it(`collapses more than ${COLLAPSE_AFTER} values of a facet into one chip that removes them all`, () => {
    const state: FilterState = { ...EMPTY_FILTERS, makes: ['A', 'B'], models: ['C', 'D'] }
    const chips = chipsOf(state)
    expect(chips).toHaveLength(1)
    expect(chips[0]).toMatchObject({ kind: 'many', facet: 'camera', count: 4 })
    expect(chips[0]!.remove(state)).toMatchObject({ makes: [], models: [] })
  })

  it('the range is one chip', () => {
    const chips = chipsOf({ ...EMPTY_FILTERS, from: '2024-01-01' })
    expect(chips).toEqual([expect.objectContaining({ field: 'range', value: '2024-01-01/' })])
    expect(chips[0]!.remove({ ...EMPTY_FILTERS, from: '2024-01-01' }).from).toBeNull()
  })

  it('date orders group, the others are flat', () => {
    expect(isDateSort('taken-asc')).toBe(true)
    expect(isDateSort('uploaded-desc')).toBe(true)
    expect(isDateSort('name-asc')).toBe(false)
    expect(isDateSort('size-desc')).toBe(false)
  })

  it('names file types and today', () => {
    expect(fileTypeLabel('image/jpeg')).toBe('JPEG')
    expect(fileTypeLabel('image/x-canon-cr2')).toBe('CR2')
    expect(fileTypeLabel('video/quicktime')).toBe('MOV')
    expect(fileTypeLabel('image/heic')).toBe('HEIC')
    expect(todayDayOfYear(new Date(2024, 11, 5))).toBe('12-05')
  })
})
