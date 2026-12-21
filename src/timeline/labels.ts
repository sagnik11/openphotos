/**
 * Dates on the timeline: group headers, tile names and the scrubber. The key is a wall clock with no time zone, so
 * every date is made with `Date.UTC` and formatted with `timeZone: 'UTC'`: nothing shifts it to the viewer's zone.
 * Formatters are cached per locale (making one costs more than formatting a hundred dates).
 */
import { activeLocale } from '../i18n/format'
import { dateOfDay, dayOf, groupParts, type GroupMode } from './groups'

const cache = new Map<string, Intl.DateTimeFormat>()

function formatter(style: 'day' | 'tile' | 'month' | 'monthShort'): Intl.DateTimeFormat {
  const locale = activeLocale()
  const key = `${locale}\u0000${style}`
  let f = cache.get(key)
  if (!f) {
    const options: Intl.DateTimeFormatOptions =
      style === 'day'
        ? { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' }
        : style === 'tile'
          ? { day: 'numeric', month: 'short', year: 'numeric' }
          : style === 'month'
            ? { month: 'long', year: 'numeric' }
            : { month: 'short', year: 'numeric' }
    f = new Intl.DateTimeFormat(locale, { ...options, timeZone: 'UTC' })
    cache.set(key, f)
  }
  return f
}

/** A group header's date: "Sat, 14 Dec 2024", "December 2024" or "2024". */
export function groupLabel(groupKey: number, mode: GroupMode): string {
  if (mode === 'year') return String(groupKey)
  if (mode === 'day') return formatter('day').format(dateOfDay(groupKey))
  const { year, month } = groupParts(groupKey, mode)
  return formatter('month').format(Date.UTC(year, (month ?? 1) - 1, 1))
}

/** A tile's date from its index key ("14 Dec 2024"): its name until the row brings the file name. */
export function tileDate(key: number): string {
  return formatter('tile').format(dateOfDay(dayOf(key)))
}

/** A month key (year * 12 + month - 1) as "December 2024" (long) or "Dec 2024" (short, the scrubber's bubble). */
export function monthLabel(monthKey: number, short = false): string {
  const year = Math.floor(monthKey / 12)
  const month = monthKey - year * 12
  return formatter(short ? 'monthShort' : 'month').format(Date.UTC(year, month, 1))
}
