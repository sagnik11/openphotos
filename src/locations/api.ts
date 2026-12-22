/**
 * Setting where photos were taken (OP-047; server/README.md, "Setting locations"). The position lives in the database;
 * the files are never changed. Suggestions come from the user's own photos only and are never applied on their own.
 */
import { postJson } from '../api/http'
import type { Place } from '../places/api'
import { fullPlaceName, placeName } from '../places/names'
import type { LatLon } from '../places/position'
import { formatCoordinates } from '../viewer/format'

export type LocationEdit = { mode: 'set'; lat: number; lon: number } | { mode: 'remove' } | { mode: 'reset' }

/** What the server takes in one request. */
export const MAX_IDS = 1000
export const MAX_DAYS = 100

export type Spot = LatLon & { place: Place | null; personalPlaces: Array<{ id: string; name: string }>; assetId: string }
/** `seconds`: when the photo there was taken, after (negative: before) the closest of the asked ones. */
export type NearSuggestion = Spot & { seconds: number }
/** `count` photos of the day have a location, all of them around this one. */
export type DaySuggestion = Spot & { day: string; count: number }

/** Where the user's own photos of the same time were taken, closest in time first. */
export const suggestNear = (ids: readonly string[]) =>
  postJson<{ suggestions: NearSuggestion[] }>('/api/assets/location/suggestions', { assetIds: ids.slice(0, MAX_IDS) }).then((r) => r.suggestions)

/** The place of each of these days ("2024-12-14") that has one. */
export const suggestDays = (days: readonly string[]) =>
  postJson<{ days: DaySuggestion[] }>('/api/assets/location/days', { days }).then((r) => r.days)

/** What to call a suggested position: a place of the user's own, else "Palolem, Goa, India", else its coordinates. */
export function spotName(spot: Spot, { short = false } = {}): string {
  const own = spot.personalPlaces[0]
  if (own) return own.name
  if (spot.place) return short ? placeName(spot.place) : fullPlaceName(spot.place)
  return formatCoordinates(spot.lat, spot.lon)
}
