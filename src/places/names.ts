/** Names, dates and coordinates of places as text. Framework-free, unit-tested in names.test.ts. */
import { parseLocal } from '../dates/zones'
import { activeLocale, formatNumber } from '../i18n/format'

type Named = { name: string; customName?: string | null }

/** What to call a place: the user's own name for it, else the gazetteer's. */
export const placeName = (place: Named): string => place.customName ?? place.name

type Inside = { region?: Named | null; country?: Named | null }

/** What a place is in, smallest first: "Goa, India". A region named like the place itself is left out. */
export function placeParents(place: Named & Inside): string {
  const names = [place.region, place.country].filter((p) => p !== null && p !== undefined).map(placeName)
  return names.filter((n, i) => n !== placeName(place) && names.indexOf(n) === i).join(', ')
}

/** "Palolem, Goa, India". */
export function fullPlaceName(place: Named & Inside): string {
  const parents = placeParents(place)
  return parents ? `${placeName(place)}, ${parents}` : placeName(place)
}

/** The dates between two wall-clock times: "Dec 12 – 19, 2024", or one date when both are the same day. */
export function formatDates(first: string | null, last: string | null): string {
  const from = first ? parseLocal(first) : null
  const to = last ? parseLocal(last) : null
  if (from === null || to === null) return ''
  return new Intl.DateTimeFormat(activeLocale(), { dateStyle: 'medium', timeZone: 'UTC' }).formatRange(Math.min(from, to), Math.max(from, to))
}

/** Letters without accents, in lower case, for finding "Ile" in "Île-de-France". */
export const fold = (text: string) =>
  text
    .normalize('NFD')
    .replace(/\p{M}/gu, '')
    .toLowerCase()

/** Whether a place answers to the text: its own name or the original one. Everything answers to no text. */
export function answersTo(place: Named, text: string): boolean {
  const wanted = fold(text.trim())
  return wanted === '' || fold(place.name).includes(wanted) || (!!place.customName && fold(place.customName).includes(wanted))
}

/** One coordinate as typed: decimal degrees within the limit, with a point or a comma; null when it is not one. */
export function parseDegrees(text: string, limit: 90 | 180): number | null {
  const value = text.trim().replace(',', '.').replace('−', '-')
  if (!/^[+-]?\d{1,3}(\.\d*)?°?$/.test(value)) return null
  const degrees = Number(value.replace('°', ''))
  return Number.isFinite(degrees) && Math.abs(degrees) <= limit ? degrees : null
}

/** A pasted pair ("15.0100, 74.0232", as maps copy it), latitude first; null when the text is not one. */
export function parsePair(text: string): { lat: number; lon: number } | null {
  const parts = text.trim().split(/\s*[,;]\s+|\s*;\s*|\s+/)
  const pair = parts.length === 2 ? parts : /^[^,]+,[^,]+$/.test(text) && text.includes('.') ? text.split(',') : null
  if (!pair) return null
  const lat = parseDegrees(pair[0]!, 90)
  const lon = parseDegrees(pair[1]!, 180)
  return lat === null || lon === null ? null : { lat, lon }
}

/** Six decimals (about 0.1 m) without trailing zeros, for the coordinate fields. */
export const degreesText = (value: number) => String(Math.round(value * 1e6) / 1e6)

/** "200 m", "1.5 km". */
export function formatDistance(metres: number): string {
  const km = metres >= 1000
  return formatNumber(km ? metres / 1000 : metres, { style: 'unit', unit: km ? 'kilometer' : 'meter', maximumFractionDigits: km && metres < 10_000 ? 1 : 0 })
}

