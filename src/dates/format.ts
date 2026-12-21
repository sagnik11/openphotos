import { activeLocale } from '../i18n/format'
import { parseLocal } from './zones'

/** A calendar date-time of the wall clock, as written (no zone conversion), in the active locale. */
export function formatWallClock(local: string, options: Intl.DateTimeFormatOptions = { dateStyle: 'medium', timeStyle: 'short' }): string {
  const ms = parseLocal(local)
  if (ms === null) return local
  return new Intl.DateTimeFormat(activeLocale(), { ...options, timeZone: 'UTC' }).format(ms)
}
