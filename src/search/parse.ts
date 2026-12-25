/**
 * What a search text says besides describing a picture: people, places, albums, dates and types, as values of the
 * filter bar (04-browse-sort-filter.md, section 7). Pure: the same text and context always give the same answer.
 *
 * Careful rather than clever. What is certain is a `part` and becomes a filter; what is only likely ("Anna", when two
 * people are called that; "beach goa") is an `offer` for the user to choose; everything else stays text.
 *
 * The words are in `src/i18n/locales/words.<language>.json`. Their order (month before year, "last" before a season) is
 * English and lives here.
 */
import { isValidDate, type Kind } from '../filters/model'
import en from '../i18n/locales/words.en.json'
import { fold } from '../places/names'

export type Words = typeof en
/**
 * Something with a name in this library. For a further kind: its case in `isSure` below and in `apply.ts`, and its
 * names in `context.ts`.
 */
export type NameKind = 'person' | 'place' | 'album' | 'tag'
export type Name = {
  kind: NameKind
  id: string
  name: string
  /** Places: the countries, whose names may stand after "the", and what else the place is inside of. */
  country?: string
  within?: string[]
  /** What the place is in ("Texas, United States"), to tell two of the same name apart. */
  detail?: string
}

export type Context = {
  /** The user's calendar day, `YYYY-MM-DD`. */
  today: string
  names: readonly Name[]
  /** Summer is December to February. */
  southern?: boolean
  /** 0 Sunday to 6 Saturday; Monday when left out. */
  weekStart?: number
  /** "favorites" means the Favorites page here. */
  favorites?: boolean
  words?: Words
}

/** What the user has said about this text: words that stay text, and what others mean (both by folded words). */
export type Said = { refused?: ReadonlySet<string>; chosen?: ReadonlyMap<string, string> }

export type Meaning =
  | { kind: NameKind; id: string }
  | { kind: 'year'; year: number }
  | { kind: 'month'; month: string }
  | { kind: 'range'; from: string | null; to: string | null }
  | { kind: 'type'; type: Kind }
  | { kind: 'favorites' }

export type Choice = {
  /** The same as the key of the filter's chip (`chipsOf`), so the two find each other. */
  key: string
  meaning: Meaning
  /** The person, place, album or tag. */
  entry?: Name
}
/** `words` are as typed, at `start` to `end`; `cutFrom` and `cutTo` take the "in" of "in Goa" along. */
type Span = { words: string; start: number; end: number; cutFrom: number; cutTo: number }
export type Part = Span & Choice
export type Offer = Span & { choices: Choice[] }

export type Parsed = {
  parts: Part[]
  offers: Offer[]
  /** The text that is left to look for. */
  rest: string
  /** Several people: all of them together, or any ("Anna or Ben"). */
  match: 'any' | 'all'
  /** The same for several tags. */
  tagsMatch: 'any' | 'all'
}

const MOST_CHOICES = 4
const MOST_OFFERS = 3
const FIRST_YEAR = 1900

export const wordsKey = (words: string) => fold(words).replace(/’/g, "'").replace(/\s+/g, ' ').trim()

// --- Tokens -------------------------------------------------------------------------------------------------------

type Token = {
  raw: string
  /** Without case and accents, and without a possessive ending. */
  word: string
  start: number
  end: number
  /** A comma or the like stands between it and the one before. */
  apart: boolean
  capital: boolean
}

function tokenize(text: string): Token[] {
  const out: Token[] = []
  let last = 0
  for (const match of text.matchAll(/[^\s,;:!?()"“”]+/gu)) {
    const raw = match[0].replace(/\.+$/, '')
    if (!raw) continue
    const start = match.index
    out.push({
      raw,
      word: wordsKey(raw).replace(/'s$/, ''),
      start,
      end: start + raw.length,
      apart: /[,;:!?()"“”]/.test(text.slice(last, start)),
      capital: /^\p{Lu}\p{Ll}/u.test(raw),
    })
    last = start + raw.length
  }
  return out
}

// --- Dates --------------------------------------------------------------------------------------------------------

const pad = (n: number, length = 2) => String(n).padStart(length, '0')
const day = (y: number, m: number, d: number) => `${pad(y, 4)}-${pad(m)}-${pad(d)}`
/** Moves a date by days, on the calendar. */
function shift(date: string, days: number): string {
  const [y, m, d] = date.split('-').map(Number)
  const at = new Date(Date.UTC(y, m - 1, d + days))
  return day(at.getUTCFullYear(), at.getUTCMonth() + 1, at.getUTCDate())
}
const lastOf = (y: number, m: number) => new Date(Date.UTC(y, m, 0)).getUTCDate()
/** The month `n` months before that of `date`. */
function monthBack(date: string, n: number): string {
  const [y, m] = date.split('-').map(Number)
  const at = y * 12 + m - 1 - n
  return `${pad(Math.floor(at / 12), 4)}-${pad((at % 12) + 1)}`
}

type Found = { length: number; meaning: Meaning; sure: boolean }

class Dates {
  private readonly year: number
  private readonly tokens: Token[]
  private readonly ctx: Context
  private readonly words: Words

  constructor(tokens: Token[], ctx: Context, words: Words) {
    this.tokens = tokens
    this.ctx = ctx
    this.words = words
    this.year = Number(ctx.today.slice(0, 4))
  }

  private is(i: number, list: readonly string[]) {
    const token = this.tokens[i]
    return !!token && list.includes(token.word)
  }

  private yearAt(i: number): number | null {
    const token = this.tokens[i]
    if (!token || !/^\d{4}$/.test(token.raw)) return null
    const year = Number(token.raw)
    return year >= FIRST_YEAR && year <= this.year ? year : null
  }

  private monthAt(i: number): number {
    return this.words.months.findIndex((names) => this.is(i, names)) + 1
  }

  private numberAt(i: number): number | null {
    const word = this.tokens[i]?.word
    if (word === undefined) return null
    const n = /^\d{1,2}$/.test(word) ? Number(word) : this.words.numbers.indexOf(word)
    return n > 0 ? n : null
  }

  private unitAt(i: number) {
    return (Object.keys(this.words.units) as Array<keyof Words['units']>).find((unit) => this.is(i, this.words.units[unit]))
  }

  /** The first of three months, in the year the season begins: winter 2024 ends in February 2025. */
  private season(name: keyof Words['seasons'], year: number): { from: string; to: string } {
    const north = { spring: 3, summer: 6, autumn: 9, winter: 12 }[name]
    const first = this.ctx.southern ? ((north + 5) % 12) + 1 : north
    const [y, m] = first > 10 ? [year + 1, first - 10] : [year, first + 2]
    return { from: day(year, first, 1), to: day(y, m, lastOf(y, m)) }
  }

  private seasonAt(i: number) {
    return (Object.keys(this.words.seasons) as Array<keyof Words['seasons']>).find((name) => this.is(i, this.words.seasons[name]))
  }

  private week(date: string): string {
    const weekday = new Date(`${date}T00:00:00Z`).getUTCDay()
    return shift(date, -((weekday - (this.ctx.weekStart ?? 1) + 7) % 7))
  }

  /** The longest date that starts at a token. */
  at(i: number): Found | null {
    return this.range(i) ?? this.relative(i) ?? this.absolute(i)
  }

  /** "2019-2021", "from 2019 to 2021", "since 2020", "before 2020". */
  private range(i: number): Found | null {
    const { words } = this
    const span = (from: number, to: number, length: number): Found | null =>
      from < to ? { length, sure: true, meaning: { kind: 'range', from: day(from, 1, 1), to: day(to, 12, 31) } } : null
    const joined = /^(\d{4})[-–](\d{4})$/.exec(this.tokens[i]!.raw)
    if (joined) {
      const [from, to] = [Number(joined[1]), Number(joined[2])]
      return from >= FIRST_YEAR && to <= this.year ? span(from, to, 1) : null
    }
    const [first, second] = [this.yearAt(i + 1), this.yearAt(i + 3)]
    if (first !== null && second !== null) {
      if (this.is(i, words.from) && this.is(i + 2, words.to)) return span(first, second, 4)
      if (this.is(i, words.between) && this.is(i + 2, words.and)) return span(first, second, 4)
    }
    if (first === null) return null
    const open = (from: string | null, to: string | null): Found => ({ length: 2, sure: true, meaning: { kind: 'range', from, to } })
    if (this.is(i, words.since)) return open(day(first, 1, 1), null)
    if (this.is(i, words.after) && first < this.year) return open(day(first + 1, 1, 1), null)
    if (this.is(i, words.before)) return open(null, day(first - 1, 12, 31))
    return null
  }

  /** "yesterday", "last summer", "last 3 months", "2 years ago". */
  private relative(i: number): Found | null {
    const { words } = this
    const { today } = this.ctx
    const range = (from: string, to: string, length: number): Found => ({ length, sure: true, meaning: { kind: 'range', from, to } })
    const month = (value: string, length: number): Found => ({ length, sure: true, meaning: { kind: 'month', month: value } })
    const year = (value: number, length: number): Found => ({ length, sure: true, meaning: { kind: 'year', year: value } })
    if (this.is(i, words.today)) return range(today, today, 1)
    if (this.is(i, words.yesterday)) return range(shift(today, -1), shift(today, -1), 1)

    const back = this.numberAt(i)
    if (back !== null && this.is(i + 2, words.ago)) {
      switch (this.unitAt(i + 1)) {
        case 'day':
          return range(shift(today, -back), shift(today, -back), 3)
        case 'week': {
          const from = shift(this.week(today), -7 * back)
          return range(from, shift(from, 6), 3)
        }
        case 'month':
          return month(monthBack(today, back), 3)
        case 'year':
          return year(this.year - back, 3)
      }
      return null
    }

    const last = this.is(i, words.last)
    if (!last && !this.is(i, words.this)) return null
    const many = last ? this.numberAt(i + 1) : null
    if (many !== null) {
      const unit = this.unitAt(i + 2)
      if (unit === 'day') return range(shift(today, 1 - many), today, 3)
      if (unit === 'week') return range(shift(today, 1 - 7 * many), today, 3)
      if (unit !== 'month' && unit !== 'year') return null
      const before = monthBack(today, unit === 'month' ? many : many * 12)
      const [y, m] = before.split('-').map(Number)
      return range(shift(day(y, m, Math.min(Number(today.slice(8)), lastOf(y, m))), 1), today, 3)
    }
    const unit = this.unitAt(i + 1)
    if (unit === 'year') return year(this.year - Number(last), 2)
    if (unit === 'month') return month(monthBack(today, Number(last)), 2)
    if (unit === 'week') {
      const from = shift(this.week(today), last ? -7 : 0)
      return range(from, shift(from, 6), 2)
    }
    if (unit === 'weekend') {
      // Saturday and Sunday. On one of them, "last weekend" is the one before.
      const weekday = new Date(`${today}T00:00:00Z`).getUTCDay()
      const onIt = weekday === 6 || weekday === 0
      const saturday = shift(today, -((weekday + 1) % 7))
      if (last) return range(shift(saturday, onIt ? -7 : 0), shift(saturday, onIt ? -6 : 1), 2)
      return onIt ? range(saturday, shift(saturday, 1), 2) : null
    }
    const season = this.seasonAt(i + 1)
    if (season) {
      // "last summer 2024" is the one of that year.
      const that = this.yearAt(i + 2) === null ? null : this.absolute(i + 1)
      if (that) return { ...that, length: 3 }
      // The last one is over; this one has begun.
      for (const y of [this.year, this.year - 1, this.year - 2]) {
        const { from, to } = this.season(season, y)
        if (last ? to < today : from <= today && Number(to.slice(0, 4)) >= this.year) return range(from, to, 2)
      }
      return null
    }
    const named = this.monthAt(i + 1)
    if (named > 0 && this.yearAt(i + 2) === null) {
      const now = Number(today.slice(5, 7))
      if (last) return month(`${named < now ? this.year : this.year - 1}-${pad(named)}`, 2)
      // "this may be it"
      return named <= now ? { ...month(`${this.year}-${pad(named)}`, 2), sure: !words.alsoWords.includes(this.tokens[i + 1]!.word) } : null
    }
    return null
  }

  /** "2024", "December 2025", "June 15, 2024", "summer of 2023", "2024-06-15". */
  private absolute(i: number): Found | null {
    const { words } = this
    const { today } = this.ctx
    const one = (date: string, length: number): Found | null => (isValidDate(date) && date <= today ? { length, sure: true, meaning: { kind: 'range', from: date, to: date } } : null)
    const inMonth = (y: number, m: number, length: number): Found | null => {
      const month = `${y}-${pad(m)}`
      return month <= today.slice(0, 7) ? { length, sure: true, meaning: { kind: 'month', month } } : null
    }
    const iso = /^(\d{4})-(\d{2})(?:-(\d{2}))?$/.exec(this.tokens[i]!.raw)
    if (iso) {
      const [y, m] = [Number(iso[1]), Number(iso[2])]
      if (y < FIRST_YEAR || m < 1 || m > 12) return null
      return iso[3] ? one(iso[0], 1) : inMonth(y, m, 1)
    }
    const dayAt = (at: number) => {
      const match = /^(\d{1,2})(st|nd|rd|th)?$/.exec(this.tokens[at]?.word ?? '')
      return match ? Number(match[1]) : 0
    }
    const month = this.monthAt(i)
    if (month > 0) {
      const direct = this.yearAt(i + 1)
      if (direct !== null) return inMonth(direct, month, 2)
      const later = this.yearAt(i + 2)
      if (later !== null && this.is(i + 1, words.of)) return inMonth(later, month, 3)
      if (later !== null && dayAt(i + 1)) return one(day(later, month, dayAt(i + 1)), 3)
      // "in June": likely the last one, but it may be any.
      if (this.is(i - 1, words.whenBefore)) {
        const y = month <= Number(today.slice(5, 7)) ? this.year : this.year - 1
        return { length: 1, sure: false, meaning: { kind: 'month', month: `${y}-${pad(month)}` } }
      }
      return null
    }
    const dayFirst = this.yearAt(i + 2)
    if (dayAt(i) && this.monthAt(i + 1) && dayFirst !== null) return one(day(dayFirst, this.monthAt(i + 1), dayAt(i)), 3)
    const season = this.seasonAt(i)
    if (season) {
      const at = this.is(i + 1, words.of) ? i + 2 : i + 1
      const y = this.yearAt(at)
      if (y === null) return null
      const { from, to } = this.season(season, y)
      return from <= today ? { length: at - i + 1, sure: true, meaning: { kind: 'range', from, to } } : null
    }
    const year = this.yearAt(i)
    // The number of a file is not a year.
    if (year === null || this.is(i - 1, words.notYearAfter)) return null
    return { length: 1, sure: true, meaning: { kind: 'year', year } }
  }
}

// --- Names and candidates -----------------------------------------------------------------------------------------

type Candidate = Choice & {
  /** Tokens `i` up to `j`. */
  i: number
  j: number
  sure: boolean
  /** The user said so. */
  chosen?: boolean
  /** Only the first name of somebody. */
  short?: boolean
}

export function keyOf(meaning: Meaning): string {
  switch (meaning.kind) {
    case 'year':
      return `year:${meaning.year}`
    case 'month':
      return `month:${meaning.month}`
    case 'range':
      return `range:${meaning.from ?? ''}/${meaning.to ?? ''}`
    case 'type':
      return `kind:${meaning.type}`
    case 'favorites':
      return 'favorites'
    default:
      return `${meaning.kind}:${meaning.id}`
  }
}

const isDate = (c: Choice) => c.meaning.kind === 'year' || c.meaning.kind === 'month' || c.meaning.kind === 'range'
const overlap = (a: { i: number; j: number }, b: { i: number; j: number }) => a.i < b.j && b.i < a.j

/** The text without some of its parts, tidied. */
export function restOf(text: string, parts: ReadonlyArray<Pick<Span, 'cutFrom' | 'cutTo'>>, words: Words = en): string {
  if (parts.length === 0) return text.trim().replace(/\s+/g, ' ')
  let out = ''
  let at = 0
  for (const part of [...parts].sort((a, b) => a.cutFrom - b.cutFrom)) {
    if (part.cutFrom > at) out += `${text.slice(at, part.cutFrom)} `
    at = Math.max(at, part.cutTo)
  }
  out += text.slice(at)
  let left = out.split(/\s+/).filter((word) => /[\p{L}\p{N}]/u.test(word) || words.and.includes(word))
  const bare = (word: string | undefined) => fold((word ?? '').replace(/[,;:!?.]+$/, ''))
  // What joined it to a part joins nothing any more. "at the beach" stays as it is.
  const joins = [...words.and, ...words.or, ...words.of, ...words.with]
  while (left.length && joins.includes(bare(left[0]))) left.shift()
  while (left.length && words.dangling.includes(bare(left.at(-1)))) left.pop()
  if (left.every((word) => words.articles.includes(bare(word)))) left = []
  return left.join(' ').replace(/[,;:]+$/, '')
}

export function parse(text: string, ctx: Context, said: Said = {}): Parsed {
  const words = ctx.words ?? en
  const tokens = tokenize(text)
  const n = tokens.length
  const is = (i: number, list: readonly string[]) => i >= 0 && i < n && list.includes(tokens[i]!.word)
  const spanWords = (i: number, j: number) => text.slice(tokens[i]!.start, tokens[j - 1]!.end)
  const alsoWord = (c: Candidate) => c.j - c.i === 1 && words.alsoWords.includes(tokens[c.i]!.word)
  const alsoPlace = (c: Candidate) => c.j - c.i === 1 && words.alsoPlaces.includes(tokens[c.i]!.word)

  // Everything that could be something.
  const found: Candidate[] = []
  const add = (i: number, length: number, meaning: Meaning, sure: boolean, more: Partial<Candidate> = {}) => {
    // "without Anna", "not 2024": there is no filter for that.
    if (is(i - 1, words.not)) return
    const spoken = wordsKey(spanWords(i, i + length))
    if (said.refused?.has(spoken)) return
    const key = keyOf(meaning)
    const wanted = said.chosen?.get(spoken)
    if (wanted !== undefined && wanted !== key) return
    // A place found by both its names.
    if (found.some((c) => c.i === i && c.j === i + length && c.key === key)) return
    found.push({ i, j: i + length, meaning, key, sure: sure || wanted !== undefined, chosen: wanted !== undefined, ...more })
  }

  const dates = new Dates(tokens, ctx, words)
  const byFirst = new Map<string, Array<{ entry: Name; tokens: string[] }>>()
  for (const entry of ctx.names) {
    const spellings = [entry.name, ...(entry.country ? ((words.countries as Record<string, string[]>)[entry.country] ?? []) : [])]
    for (const spelling of spellings) {
      const parts = tokenize(spelling).map((t) => t.word)
      if (!parts.length) continue
      const list = byFirst.get(parts[0]!)
      if (list) list.push({ entry, tokens: parts })
      else byFirst.set(parts[0]!, [{ entry, tokens: parts }])
    }
  }
  for (let i = 0; i < n; i++) {
    const date = dates.at(i)
    if (date) add(i, date.length, date.meaning, date.sure)
    for (const type of Object.keys(words.kinds) as Array<keyof Words['kinds']>) if (is(i, words.kinds[type])) add(i, 1, { kind: 'type', type }, true)
    if (ctx.favorites && is(i, words.favorites)) add(i, 1, { kind: 'favorites' }, true)
    for (const { entry, tokens: name } of byFirst.get(tokens[i]!.word) ?? []) {
      const { kind, id } = entry
      if (i + name.length <= n && name.every((word, k) => tokens[i + k]!.word === word)) add(i, name.length, { kind, id }, true, { entry })
      else if (kind === 'person') add(i, 1, { kind, id }, false, { entry, short: true })
    }
  }

  // What is certain. Whether a place or an album stands by itself depends on what is certain around it: again until
  // nothing changes.
  let sure = new Set(found.filter((c) => c.sure && (isDate(c) || c.meaning.kind === 'person')))
  const covered = (i: number, except: Candidate) => [...sure].some((c) => c !== except && !overlap(c, except) && c.i <= i && i < c.j)
  /** Nothing else is said right before it, or right after it. */
  const openBefore = (c: Candidate) => c.i === 0 || tokens[c.i]!.apart || covered(c.i - 1, c) || (is(c.i - 1, [...words.and, ...words.or]) && covered(c.i - 2, c))
  const openAfter = (c: Candidate) => c.j === n || tokens[c.j]!.apart || covered(c.j, c) || is(c.j, [...words.whereBefore, ...words.with]) || (is(c.j, [...words.and, ...words.or]) && covered(c.j + 1, c))
  const samePerson = (c: Candidate) => found.some((o) => o.meaning.kind === 'person' && o.i === c.i && o.j >= c.j && o.key !== c.key)

  const sameWords = (a: Candidate, b: Candidate) => a.i === b.i && a.j === b.j
  /** "tagged Anna", "the tag Anna" */
  const calledTag = (c: Candidate) => is(c.i - 1, words.tag) && found.some((o) => o.meaning.kind === 'tag' && sameWords(o, c))

  const isSure = (c: Candidate): boolean => {
    if (c.chosen) return true
    if (!c.sure || (c.meaning.kind !== 'tag' && calledTag(c))) return false
    const first = tokens[c.i]!
    switch (c.meaning.kind) {
      case 'person': {
        // Two people of that name, a place ("in Paris"), whoever took the picture ("by Anna"), somebody else ("Anna
        // Karenina").
        if (samePerson(c) || is(c.i - 1, words.by)) return false
        if (is(c.i - 1, words.whereBefore) && !is(c.i - 1, words.from)) return false
        const next = tokens[c.j]
        if (first.capital && next?.capital && !next.apart && !found.some((o) => o.i === c.j)) return false
        if (!alsoWord(c) && !alsoPlace(c)) return true
        // Rose, and a rose: only when it is all there is, with "with", next to another person, or with a capital
        // letter that the start of a text does not explain.
        const linked = (at: number) => found.some((o) => o.meaning.kind === 'person' && !alsoWord(o) && !alsoPlace(o) && o.sure && o.i <= at && at < o.j)
        return (
          (c.i === 0 && c.j === n) ||
          is(c.i - 1, words.with) ||
          (is(c.i - 1, words.and) && linked(c.i - 2)) ||
          (is(c.j, words.and) && linked(c.j + 1)) ||
          (c.i > 0 && first.capital && !is(c.i - 1, words.articles))
        )
      }
      case 'place': {
        const the = !!c.entry?.country && is(c.i - 1, words.the)
        const where = is(c.i - (the ? 2 : 1), words.whereBefore)
        if (alsoWord(c)) return (where && first.capital) || (c.i === 0 && c.j === n)
        return where || (openBefore(c) && openAfter(c))
      }
      case 'album':
        if (is(c.i - 1, words.album) || is(c.j, words.album)) return true
        return c.j - c.i > 1 && openBefore(c) && openAfter(c)
      case 'tag':
        // Most tags are words that describe a picture ("beach"): one word alone stays text, which finds the tag by its
        // name as well, and is a question. Anything else of the same name goes first.
        if (calledTag(c)) return true
        if (found.some((o) => o.meaning.kind !== 'tag' && o.sure && sameWords(o, c))) return false
        return c.j - c.i > 1 && openBefore(c) && openAfter(c)
      case 'type':
        // "videos of Anna", "wedding photos", not "photos on a wall".
        return c.j === n || tokens[c.j]!.apart || covered(c.j, c) || is(c.j, words.afterKind) || (is(c.j, words.tag) && covered(c.j + 1, c)) || (c.i === 0 && c.meaning.type === 'video')
      case 'favorites':
        return openBefore(c) || c.j === n || covered(c.j, c) || is(c.j, words.afterKind)
      default:
        return true
    }
  }
  for (let round = 0; round < 4; round++) {
    const next = new Set(found.filter(isSure))
    const same = next.size === sure.size && [...next].every((c) => sure.has(c))
    sure = next
    if (same) break
  }

  // What is inside a longer one says nothing of its own ("Goa" in the album "Goa trip"). A person in a date does: it
  // may be "with June, 2024" or "June 2024".
  const inside = (a: Candidate, b: Candidate) => b.i <= a.i && b.j >= a.j && b.j - b.i > a.j - a.i && !(a.meaning.kind === 'person' && isDate(b))
  // The same name for a place and one in it (Luxembourg): the larger one.
  const larger = (a: Candidate, b: Candidate) => a.i === b.i && a.j === b.j && a.meaning.kind === 'place' && !!b.entry?.within?.includes(a.meaning.id)
  const certain = [...sure].filter((a) => a.chosen || ![...sure].some((b) => a !== b && (inside(a, b) || larger(b, a) || (!!b.chosen && overlap(a, b)))))
  // Two answers for the same words, or a list that no filter can say: nobody guesses.
  const isDoubtful = (a: Candidate) => {
    if (a.chosen) return false
    if (certain.some((b) => a !== b && overlap(a, b))) return true
    // "Anna or a dog": what is on the other side of "or" has to be the same kind of filter.
    const first = a.meaning.kind === 'tag' && is(a.i - 1, words.tag) ? a.i - 1 : a.i
    const sides = [
      [first - 1, first - 2],
      [a.j, a.meaning.kind === 'tag' && is(a.j + 1, words.tag) ? a.j + 2 : a.j + 1],
    ] as const
    return sides.some(([or, other]) => is(or, words.or) && !certain.some((o) => o.i <= other && other < o.j && (o.meaning.kind === a.meaning.kind || (isDate(o) && isDate(a)))))
  }
  let taken = certain.filter((c) => !isDoubtful(c))
  // Years and months add up; a range with anything else would leave nothing.
  const when = taken.filter(isDate)
  if (when.length > 1 && when.some((c) => c.meaning.kind === 'range')) taken = taken.filter((c) => !isDate(c))
  taken.sort((a, b) => a.i - b.i)

  const span = (c: Pick<Candidate, 'i' | 'j' | 'meaning' | 'entry'>): Span => {
    let from = c.i
    let to = c.j
    const { kind } = c.meaning
    const people = kind === 'person'
    if (kind === 'place') {
      if (c.entry?.country && is(from - 1, words.the)) from--
      if (is(from - 1, words.whereBefore)) from--
    } else if (kind === 'album') {
      if (is(from - 1, words.album)) from--
      else if (is(to, words.album)) to++
      if (is(from - 1, words.the)) from--
      if (is(from - 1, words.whereBefore)) from--
    } else if (kind === 'tag') {
      if (is(from - 1, words.tag)) from--
      if (is(from - 1, [...words.the, ...words.with])) from--
      if (is(from - 1, words.with)) from--
    } else if (people) {
      if (is(from - 1, [...words.with, ...words.of, ...words.from])) from--
    } else if (kind === 'type' || kind === 'favorites') {
      if (is(from - 1, words.articles)) from--
      if (is(to, words.of)) to++
    } else {
      if (is(from - 1, words.the)) from--
      if (is(from - 1, words.whenBefore)) from--
    }
    if (is(from - 1, [...words.and, ...words.or])) from--
    return { words: spanWords(c.i, c.j), start: tokens[c.i]!.start, end: tokens[c.j - 1]!.end, cutFrom: tokens[from]!.start, cutTo: tokens[to - 1]!.end }
  }
  const choice = ({ key, meaning, entry }: Candidate): Choice => ({ key, meaning, ...(entry && { entry }) })
  const parts: Part[] = []
  for (const c of taken) if (!parts.some((p) => p.key === c.key)) parts.push({ ...span(c), ...choice(c) })

  // Likely, not certain. A name that is an ordinary word is not worth a question unless something speaks for it.
  const offers: Offer[] = []
  const open = found.filter((c) => !taken.some((o) => overlap(o, c)))
  const plain = (c: Candidate) => alsoWord(c) && c.meaning.kind === 'person' && c.short
  for (const c of [...open].sort((a, b) => a.i - b.i || b.j - b.i - (a.j - a.i))) {
    if (c.meaning.kind === 'type' || c.meaning.kind === 'favorites' || plain(c)) continue
    const at = offers.find((o) => o.start < tokens[c.j - 1]!.end && tokens[c.i]!.start < o.end)
    if (at) {
      if (at.choices.length < MOST_CHOICES && !at.choices.some((o) => o.key === c.key) && at.words === spanWords(c.i, c.j)) at.choices.push(choice(c))
      continue
    }
    if (offers.length < MOST_OFFERS) offers.push({ ...span(c), choices: [choice(c)] })
  }

  const orBefore = (c: Candidate) => is(c.i - (c.meaning.kind === 'tag' && is(c.i - 1, words.tag) ? 2 : 1), words.or)
  const matchOf = (kind: NameKind) => {
    const list = taken.filter((c) => c.meaning.kind === kind)
    return list.length > 1 && list.slice(1).every(orBefore) ? 'any' : 'all'
  }
  return { parts, offers, rest: restOf(text, parts, words), match: matchOf('person'), tagsMatch: matchOf('tag') }
}
