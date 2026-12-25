/** What was understood in a search text, as the state of the filter bar. */
import type { FilterState } from '../filters/model'
import type { Choice, Meaning, NameKind, Parsed } from './parse'

/**
 * The text has the say about what it names: its dates, places, albums and types take the place of those chosen
 * before. People and tags are added, so that "Ben" after "Anna" finds the two together.
 */
export function applyParts(state: FilterState, parts: readonly Choice[], { match, tagsMatch }: Pick<Parsed, 'match' | 'tagsMatch'> = { match: 'all', tagsMatch: 'all' }): FilterState {
  const next = { ...state }
  const of = <K extends Meaning['kind']>(kind: K) => parts.map((p) => p.meaning).filter((m): m is Extract<Meaning, { kind: K }> => m.kind === kind)
  const ids = (kind: NameKind) => parts.flatMap(({ meaning: m }) => (m.kind === kind ? [m.id] : []))
  const years = of('year').map((m) => m.year)
  const months = of('month').map((m) => m.month)
  const range = of('range')[0]
  if (years.length || months.length || range) Object.assign(next, { years, months, from: range?.from ?? null, to: range?.to ?? null, onThisDay: null })
  if (of('type').length) next.kinds = of('type').map((m) => m.type)
  if (ids('place').length) Object.assign(next, { places: ids('place'), location: null })
  if (ids('album').length) next.albums = ids('album')
  const people = ids('person')
  if (people.length) {
    next.personIds = [...new Set([...state.personIds, ...people])]
    // More than one chosen before: how they count was chosen, too.
    if (state.personIds.length < 2 && next.personIds.length > 1) next.peopleMatch = state.personIds.length ? 'all' : match
  }
  const tags = ids('tag')
  if (tags.length) {
    next.tagIds = [...new Set([...state.tagIds, ...tags])]
    if (state.tagIds.length < 2 && next.tagIds.length > 1) next.tagsMatch = state.tagIds.length ? 'all' : tagsMatch
  }
  return next
}
