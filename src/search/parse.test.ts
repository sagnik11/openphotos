import { describe, expect, it } from 'vitest'
import { parse, restOf, wordsKey, type Context, type Name } from './parse'

const person = (name: string, id = name): Name => ({ kind: 'person', id, name })
const album = (name: string): Name => ({ kind: 'album', id: name, name })
const tag = (name: string, id = name): Name => ({ kind: 'tag', id, name })
const place = (name: string, more: Partial<Name> = {}): Name => ({ kind: 'place', id: name, name, ...more })

// A Friday.
const ctx: Context = {
  today: '2026-12-25',
  favorites: true,
  names: [
    person('Anna'),
    person('Ben'),
    person('José'),
    person('Rose'),
    person('June'),
    person('Clara Berg'),
    person('Clara Holm'),
    person('Emil Holm'),
    person('Grandma Ida'),
    album('Goa trip'),
    album('Wedding'),
    album('Summer 2023'),
    place('India', { country: 'IN' }),
    place('Goa', { within: ['India'] }),
    place('Paris', { within: ['France'] }),
    place('France', { country: 'FR' }),
    place('United States', { country: 'US' }),
    place('Nice', { within: ['France'] }),
    place('Luxembourg', { country: 'LU', id: 'LU' }),
    place('Luxembourg', { id: 'city', within: ['LU'] }),
    place('São Paulo'),
    place("Grandma's house"),
    tag('Boat'),
    tag('To print'),
    tag('Best of'),
  ],
}

/** "person:Anna · range:2026-06-01/2026-08-31 | at the beach | ? Clara: person:Clara Berg, person:Clara Holm" */
function said(text: string, context: Context = ctx, more: Parameters<typeof parse>[2] = {}): string {
  const { parts, rest, offers, match, tagsMatch } = parse(text, context, more)
  const several = (kind: string) => parts.filter((p) => p.meaning.kind === kind).length > 1
  return [
    parts.map((p) => p.key).join(' · ') + (several('person') ? ` (${match})` : '') + (several('tag') ? ` (tags: ${tagsMatch})` : ''),
    rest,
    ...offers.map((o) => `? ${o.words}: ${o.choices.map((c) => c.key).join(', ')}`),
  ].join(' | ')
}

describe('parse', () => {
  it.each<[text: string, understood: string]>([
    // The example of the task, and what is only a description.
    ['Anna at the beach last summer', 'person:Anna · range:2026-06-01/2026-08-31 | at the beach'],
    ['birthday cake', ' | birthday cake'],
    ['red car in the snow', ' | red car in the snow'],
    ['', ' | '],

    // Dates.
    ['2024', 'year:2024 | '],
    ['beach in 2024', 'year:2024 | beach'],
    ['December 2025', 'month:2025-12 | '],
    ['snow, Dec 2025', 'month:2025-12 | snow'],
    ['june 15, 2024', 'range:2024-06-15/2024-06-15 | '],
    ['15 june 2024', 'range:2024-06-15/2024-06-15 | '],
    ['2024-06', 'month:2024-06 | '],
    ['yesterday', 'range:2026-12-24/2026-12-24 | '],
    ['dogs today', 'range:2026-12-25/2026-12-25 | dogs'],
    ['last week', 'range:2026-12-14/2026-12-20 | '],
    ['last weekend', 'range:2026-12-19/2026-12-20 | '],
    ['last month', 'month:2026-11 | '],
    ['last year', 'year:2025 | '],
    ["last year's garden", 'year:2025 | garden'],
    ['last 3 months', 'range:2026-09-26/2026-12-25 | '],
    ['two years ago', 'year:2024 | '],
    ['last winter', 'range:2025-12-01/2026-02-28 | '],
    ['this winter', 'range:2026-12-01/2027-02-28 | '],
    ['summer 2024', 'range:2024-06-01/2024-08-31 | '],
    ['last may', 'month:2026-05 | '],
    ['since 2020', 'range:2020-01-01/ | '],
    ['before 2020', 'range:/2019-12-31 | '],
    ['2019-2021', 'range:2019-01-01/2021-12-31 | '],
    ['from 2019 to 2021', 'range:2019-01-01/2021-12-31 | '],
    ['2023 or 2024', 'year:2023 · year:2024 | '],

    // Not dates.
    ['Christmas', ' | Christmas'],
    ['Christmas 2024', 'year:2024 | Christmas'],
    ['may', ' | may'],
    ['march of the penguins', ' | march of the penguins'],
    ['this may be it', ' | this may be it | ? this may: month:2026-05'],
    ['summer dress', ' | summer dress'],
    ['the last supper', ' | the last supper'],
    ['2030', ' | 2030'],
    ['IMG 2024', ' | IMG 2024'],
    ['IMG_2024.jpg', ' | IMG_2024.jpg'],
    ['swimming in july', ' | swimming in july | ? july: month:2026-07'],
    ['last summer 2024', 'range:2024-06-01/2024-08-31 | '],

    // People.
    ['anna 2024', 'person:Anna · year:2024 | '],
    ['jose on a horse', 'person:José | on a horse'],
    ["Anna's birthday", 'person:Anna | birthday'],
    ['photos of Anna and Ben', 'type:photo · person:Anna · person:Ben (all) | '],
    ['Anna or Ben skiing', 'person:Anna · person:Ben (any) | skiing'],
    ['Anna with a dog', 'person:Anna | a dog'],
    ['clara berg', 'person:Clara Berg | '],
    ['grandma ida cooking', 'person:Grandma Ida | cooking'],
    ['annapurna', ' | annapurna'],

    // Not certainly people.
    ['Clara on a bike', ' | Clara on a bike | ? Clara: person:Clara Berg, person:Clara Holm'],
    ['emil', ' | emil | ? emil: person:Emil Holm'],
    ['Anna Karenina', ' | Anna Karenina | ? Anna: person:Anna'],
    ['photos by Anna', 'type:photo | by Anna | ? Anna: person:Anna'],
    ['not Anna', ' | not Anna'],
    ['Anna or a dog', ' | Anna or a dog | ? Anna: person:Anna'],
    ['Rose', 'person:Rose | '],
    ['roses', ' | roses'],
    ['a red rose', ' | a red rose | ? rose: person:Rose'],
    ['Anna and Rose', 'person:Anna · person:Rose (all) | '],
    ['June', 'person:June | '],
    ['June 2024', 'month:2024-06 | '],
    ['in June', ' | in June | ? June: month:2026-06, person:June'],

    // Places.
    ['Paris', 'place:Paris | '],
    ['paris hilton', ' | paris hilton | ? paris: place:Paris'],
    ['sunset in goa', 'place:Goa | sunset'],
    ['goa 2024', 'place:Goa · year:2024 | '],
    ['Anna in São Paulo', 'person:Anna · place:São Paulo | '],
    ['a road trip in the usa', 'place:United States | a road trip'],
    ['nice weather', ' | nice weather | ? nice: place:Nice'],
    ['a walk in Nice', 'place:Nice | a walk'],
    ['Luxembourg', 'place:LU | '],
    ["dinner at grandma's house", "place:Grandma's house | dinner"],

    // Albums.
    ['goa trip', 'album:Goa trip | '],
    ['wedding dress', ' | wedding dress | ? wedding: album:Wedding'],
    ['dancing in the album Wedding', 'album:Wedding | dancing'],

    // Tags. One word is a description first, and the text finds the tag as well.
    ['to print', 'tag:To print | '],
    ['Anna, to print', 'person:Anna · tag:To print | '],
    ['tagged to print or best of', 'tag:To print · tag:Best of (tags: any) | '],
    ['tagged boat or tagged best of', 'tag:Boat · tag:Best of (tags: any) | '],
    ['Anna and Ben, tagged to print or best of', 'person:Anna · person:Ben · tag:To print · tag:Best of (all) (tags: any) | '],
    ['boat', ' | boat | ? boat: tag:Boat'],
    ['tagged boat', 'tag:Boat | '],
    ['dogs with the tag boat', 'tag:Boat | dogs'],
    ['photos tagged boat 2024', 'type:photo · tag:Boat · year:2024 | '],
    ['a map to print out', ' | a map to print out | ? to print: tag:To print'],
    ['boats', ' | boats'],
    ['not tagged', ' | not tagged'],

    // Types, and favorites.
    ['videos', 'type:video | '],
    ['videos of Anna', 'type:video · person:Anna | '],
    ['beach videos 2024', 'type:video · year:2024 | beach'],
    ['photos on a wall', ' | photos on a wall'],
    ['a photo of a cake', ' | a photo of a cake'],
    ['my favorites from 2024', 'favorites · year:2024 | '],
  ])('%j', (text, understood) => {
    expect(said(text).replaceAll('kind:', 'type:')).toBe(understood)
  })

  it('lets two meanings of the same words be chosen', () => {
    const names = [person('Paris', 'p'), ...ctx.names]
    expect(said('Paris', { ...ctx, names })).toBe(' | Paris | ? Paris: person:p, place:Paris')
    expect(said('dinner in Paris', { ...ctx, names })).toBe('place:Paris | dinner')
    expect(said('paris hilton', { ...ctx, names })).toContain('| paris hilton | ?')
    expect(said('Paris', { ...ctx, names }, { chosen: new Map([['paris', 'person:p']]) })).toBe('person:p | ')
  })

  it('takes a person, a place or an album before a tag of the same name', () => {
    const names = [...ctx.names, tag('Anna', 't'), tag('São Paulo', 't2'), tag('Goa trip', 't3')]
    expect(said('Anna', { ...ctx, names })).toBe('person:Anna | ')
    expect(said('São Paulo', { ...ctx, names })).toBe('place:São Paulo | ')
    expect(said('goa trip', { ...ctx, names })).toBe('album:Goa trip | ')
    expect(said('tagged Anna', { ...ctx, names })).toBe('tag:t | ')
    expect(said('tagged Anna', ctx)).toBe('person:Anna | tagged')
  })

  it('does not choose between two people of one name', () => {
    const names = [person('Anna', '1'), person('Anna', '2')]
    expect(said('Anna 2024', { ...ctx, names })).toBe('year:2024 | Anna | ? Anna: person:1, person:2')
    // Nor between somebody and somebody whose name goes on.
    expect(said('Anna', { ...ctx, names: [person('Anna'), person('Anna Berg')] })).toBe(' | Anna | ? Anna: person:Anna, person:Anna Berg')
    expect(said('Anna Berg', { ...ctx, names: [person('Anna'), person('Anna Berg')] })).toBe('person:Anna Berg | ')
  })

  it('leaves alone what was turned back into text', () => {
    expect(said('Anna at the beach 2024', ctx, { refused: new Set(['anna']) })).toBe('year:2024 | Anna at the beach')
  })

  it('knows no names without a context, and dates all the same', () => {
    expect(said('Anna in Goa last year', { today: ctx.today, names: [] })).toBe('year:2025 | Anna in Goa')
    expect(said('favorites', { today: ctx.today, names: [] })).toBe(' | favorites')
  })

  it('counts from the day of the user', () => {
    const on = (today: string, text: string) => parse(text, { today, names: [] }).parts[0]?.key
    expect(on('2026-07-10', 'last summer')).toBe('range:2025-06-01/2025-08-31')
    expect(on('2026-07-10', 'this summer')).toBe('range:2026-06-01/2026-08-31')
    expect(on('2026-01-10', 'last winter')).toBe('range:2024-12-01/2025-02-28')
    expect(on('2026-01-01', 'yesterday')).toBe('range:2025-12-31/2025-12-31')
    expect(on('2026-01-31', 'last month')).toBe('month:2025-12')
    expect(on('2026-03-31', 'last 1 month')).toBe('range:2026-03-01/2026-03-31')
    expect(on('2026-12-27', 'last weekend')).toBe('range:2026-12-19/2026-12-20')
    expect(parse('last week', { today: '2026-12-25', names: [], weekStart: 0 }).parts[0]?.key).toBe('range:2026-12-13/2026-12-19')
  })

  it('has summer in December in the south', () => {
    const south = (text: string) => parse(text, { today: '2026-12-25', names: [], southern: true }).parts[0]?.key
    expect(south('last summer')).toBe('range:2025-12-01/2026-02-28')
    expect(south('this summer')).toBe('range:2026-12-01/2027-02-28')
    expect(south('winter 2024')).toBe('range:2024-06-01/2024-08-31')
    expect(south('autumn 2024')).toBe('range:2024-03-01/2024-05-31')
    expect(south('spring 2024')).toBe('range:2024-09-01/2024-11-30')
  })

  it('takes one filter back into the text, where it was', () => {
    const text = 'Anna at the beach in 2024'
    const { parts } = parse(text, ctx)
    expect(restOf(text, parts.filter((p) => p.key !== 'person:Anna'))).toBe('Anna at the beach')
    expect(restOf(text, parts.filter((p) => p.key !== 'year:2024'))).toBe('at the beach in 2024')
    expect(wordsKey('  José’s  Boat ')).toBe("jose's boat")
  })

  it('never fails on odd text', () => {
    for (const text of ['   ', ',,,', 'and', '& or', 'in in in', '"Anna"', '2024 '.repeat(40), '😀 Anna', '1 2 3 ago', 'last', 'from 2021 to 2019']) expect(() => parse(text, ctx)).not.toThrow()
    expect(said('"Anna"')).toBe('person:Anna | ')
  })
})
