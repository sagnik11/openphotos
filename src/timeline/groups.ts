/**
 * Group keys for the timeline (04-browse-sort-filter.md section 3.2): the capture wall clock (`takenAt.local`, the
 * index key) truncated to a day, a month or a year. The key has no time zone and is never converted, so a photo taken
 * at 23:30 in Tokyo stays on its Tokyo date wherever the library is viewed. Everything here is integer arithmetic on
 * the key; nothing reads the viewer's time zone.
 */
import { US_PER_DAY } from './format'

export type GroupMode = 'day' | 'month' | 'year'

/**
 * How the layout groups: by day, month or year, or `flat` (one run of justified rows with no headers) for orders that
 * are not by date (name, size), where a day header would split the run at random.
 */
export type LayoutMode = GroupMode | 'flat'

/** Days since 1970-01-01 of a key (negative before 1970). */
export const dayOf = (key: number): number => Math.floor(key / US_PER_DAY)

/**
 * Days since 1970-01-01 to [year, month 1-12, day 1-31] in the proleptic Gregorian calendar (H. Hinnant's
 * `civil_from_days`, public domain).
 */
export function civilFromDays(days: number): [number, number, number] {
  const z = days + 719468
  const era = Math.floor(z / 146097)
  const doe = z - era * 146097
  const yoe = Math.floor((doe - Math.floor(doe / 1460) + Math.floor(doe / 36524) - Math.floor(doe / 146096)) / 365)
  const doy = doe - (365 * yoe + Math.floor(yoe / 4) - Math.floor(yoe / 100))
  const mp = Math.floor((5 * doy + 2) / 153)
  const d = doy - Math.floor((153 * mp + 2) / 5) + 1
  const m = mp < 10 ? mp + 3 : mp - 9
  const y = yoe + era * 400 + (m <= 2 ? 1 : 0)
  return [y, m, d]
}

/** Month key: year * 12 + (month - 1). */
export const monthKey = (year: number, month: number): number => year * 12 + month - 1

export const monthOfDay = (days: number): number => {
  const [y, m] = civilFromDays(days)
  return monthKey(y, m)
}

/**
 * A function from index key to group key: the day ordinal, the month key or the year. It remembers the last day it
 * converted, since neighbouring items almost always share one.
 */
export function groupKeyFn(mode: LayoutMode): (key: number) => number {
  if (mode === 'flat') return () => 0
  if (mode === 'day') return dayOf
  let lastDay = Number.NaN
  let lastMonth = 0
  let lastYear = 0
  return (key: number) => {
    const day = dayOf(key)
    if (day !== lastDay) {
      const [y, m] = civilFromDays(day)
      lastDay = day
      lastMonth = monthKey(y, m)
      lastYear = y
    }
    return mode === 'month' ? lastMonth : lastYear
  }
}

/** The month key of a group key (for the scrubber's month table). */
export function monthOfGroup(groupKey: number, mode: GroupMode): number {
  if (mode === 'day') return monthOfDay(groupKey)
  return groupKey // month mode; year mode builds its month table per block
}

/** The parts of a group key, for headers ("Sat 14 Dec 2024", "December 2024", "2024"). */
export function groupParts(groupKey: number, mode: GroupMode): { year: number; month?: number; day?: number } {
  if (mode === 'year') return { year: groupKey }
  if (mode === 'month') return { year: Math.floor(groupKey / 12), month: (groupKey % 12 + 12) % 12 + 1 }
  const [year, month, day] = civilFromDays(groupKey)
  return { year, month, day }
}

/** A day ordinal as "2024-12-14". */
export function isoDay(days: number): string {
  const [y, m, d] = civilFromDays(days)
  return `${String(y).padStart(4, '0')}-${String(m).padStart(2, '0')}-${String(d).padStart(2, '0')}`
}

/** A `Date` whose UTC fields are the wall clock of a day ordinal: format it with `timeZone: 'UTC'`. */
export const dateOfDay = (days: number): Date => new Date(days * 86_400_000)
