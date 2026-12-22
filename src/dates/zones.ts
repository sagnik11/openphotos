/**
 * Time zones through `Intl` (no bundled database): the zone list for the picker and the offset of a zone at an
 * instant or at a wall clock. Mirrors the server's rules (`openphotos.library.dates`): a wall clock in the
 * spring-forward gap, or in the fall-back hour, takes the offset from before the change.
 * (No imports from the app: the browser tests' mock server uses this file in Node.)
 */
const MINUTE = 60_000
const DAY = 24 * 60 * MINUTE

const formatters = new Map<string, Intl.DateTimeFormat>()

function formatter(zone: string): Intl.DateTimeFormat {
  let f = formatters.get(zone)
  if (!f) {
    f = new Intl.DateTimeFormat('en-US', {
      timeZone: zone,
      hourCycle: 'h23',
      year: 'numeric',
      month: 'numeric',
      day: 'numeric',
      hour: 'numeric',
      minute: 'numeric',
      second: 'numeric',
    })
    formatters.set(zone, f)
  }
  return f
}

/** Whether the browser knows this IANA zone. */
export function isZone(zone: string): boolean {
  try {
    formatter(zone)
    return true
  } catch {
    return false
  }
}

/** The zone's offset in minutes east of UTC at an instant (milliseconds since the epoch). */
export function offsetAtInstant(zone: string, utcMs: number): number {
  const parts: Record<string, number> = {}
  for (const p of formatter(zone).formatToParts(utcMs)) if (p.type !== 'literal') parts[p.type] = Number(p.value)
  const asUtc = Date.UTC(parts.year!, parts.month! - 1, parts.day!, parts.hour!, parts.minute!, parts.second!)
  return Math.round((asUtc - Math.floor(utcMs / 1000) * 1000) / MINUTE)
}

/** The offset at a wall clock (given as the milliseconds of that wall clock read as UTC). */
export function offsetAtWall(zone: string, wallMs: number): number {
  const before = offsetAtInstant(zone, wallMs - DAY)
  const after = offsetAtInstant(zone, wallMs + DAY)
  if (before === after) return before
  const valid = (offset: number) => offsetAtInstant(zone, wallMs - offset * MINUTE) === offset
  if (valid(before)) return before // first occurrence of a repeated hour
  return valid(after) ? after : before // a wall clock that never happened: the offset before the change
}

/** "UTC+05:30", "UTC-08:00", "UTC" */
export function formatOffset(minutes: number): string {
  if (minutes === 0) return 'UTC'
  const sign = minutes < 0 ? '-' : '+'
  const abs = Math.abs(minutes)
  return `UTC${sign}${String(Math.floor(abs / 60)).padStart(2, '0')}:${String(abs % 60).padStart(2, '0')}`
}

const FALLBACK = [
  'Africa/Cairo',
  'Africa/Johannesburg',
  'Africa/Lagos',
  'America/Anchorage',
  'America/Argentina/Buenos_Aires',
  'America/Chicago',
  'America/Denver',
  'America/Los_Angeles',
  'America/Mexico_City',
  'America/New_York',
  'America/Sao_Paulo',
  'America/Toronto',
  'Asia/Dubai',
  'Asia/Hong_Kong',
  'Asia/Kolkata',
  'Asia/Seoul',
  'Asia/Shanghai',
  'Asia/Singapore',
  'Asia/Tokyo',
  'Australia/Sydney',
  'Europe/Berlin',
  'Europe/London',
  'Europe/Madrid',
  'Europe/Moscow',
  'Europe/Paris',
  'Pacific/Auckland',
  'Pacific/Honolulu',
]

/** Every IANA zone the browser offers (`Intl.supportedValuesOf`), or a short list where it does not exist. */
export function timeZones(): string[] {
  const supported = (Intl as { supportedValuesOf?: (key: string) => string[] }).supportedValuesOf
  let list: string[] = []
  try {
    list = supported ? supported('timeZone') : []
  } catch {
    list = []
  }
  if (list.length === 0) list = FALLBACK
  // `UTC` is not in every engine's list but is always valid.
  return list.includes('UTC') ? list : ['UTC', ...list]
}

/** The browser's own zone, to preselect in the picker. */
export function browserZone(): string | null {
  try {
    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone
    return zone && isZone(zone) ? zone : null
  } catch {
    return null
  }
}

/** "Europe/Berlin (UTC+01:00)" with the offset now, so zones can be told apart. */
export function zoneLabel(zone: string, now = Date.now()): string {
  try {
    return `${zone.replaceAll('_', ' ')} (${formatOffset(offsetAtInstant(zone, now))})`
  } catch {
    return zone
  }
}

/** `YYYY-MM-DDTHH:MM[:SS]` as the milliseconds of that wall clock read as UTC; null when it is not one. */
export function parseLocal(local: string): number | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2}))?/.exec(local)
  if (!m) return null
  const [, y, mo, d, h, mi, s] = m
  const ms = Date.UTC(Number(y), Number(mo) - 1, Number(d), Number(h), Number(mi), Number(s ?? 0))
  // Date.UTC rolls 31 February over: reject it.
  const back = new Date(ms)
  if (back.getUTCMonth() !== Number(mo) - 1 || back.getUTCDate() !== Number(d)) return null
  return ms
}

/** The wall clock of a millisecond value, `YYYY-MM-DDTHH:MM:SS`. */
export function toLocal(ms: number): string {
  return new Date(ms).toISOString().slice(0, 19)
}
