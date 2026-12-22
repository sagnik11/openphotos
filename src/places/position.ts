/** The state of a position being chosen (`LocationPicker`): text as typed, and what it means. */
import { degreesText, parseDegrees, parsePair } from './names'

export type LatLon = { lat: number; lon: number }

/** `value` is null while the fields do not hold a position. */
export type PickerState = { lat: string; lon: string; value: LatLon | null }

export const pickerState = (value: LatLon | null): PickerState => ({
  lat: value ? degreesText(value.lat) : '',
  lon: value ? degreesText(value.lon) : '',
  value: value && { lat: value.lat, lon: value.lon },
})

/**
 * The state after a change to a field. A pasted "15.0100, 74.0232" fills both. Typed a letter at a time the same text
 * is the position already, but stays where it is until the field is left (`settled`): "15.01, 7" is a pair too, and
 * moving it away would send the rest into the wrong place.
 */
export function typed(state: PickerState, field: 'lat' | 'lon', text: string): PickerState {
  const next = { lat: state.lat, lon: state.lon, [field]: text }
  const pair = parsePair(text)
  if (pair) return Math.abs(text.length - state[field].length) > 1 ? pickerState(pair) : { ...next, value: pair }
  const lat = parseDegrees(next.lat, 90)
  const lon = parseDegrees(next.lon, 180)
  return { ...next, value: lat === null || lon === null ? null : { lat, lon } }
}

/** The state once a field is left: a pair typed into one of them goes into both. */
export const settled = (state: PickerState): PickerState => (parsePair(state.lat) || parsePair(state.lon) ? pickerState(state.value) : state)
