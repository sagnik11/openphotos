/**
 * Correcting dates (OP-042) on the client: the edit the dialog builds, the request it becomes, and a preview of
 * what the server will do (`openphotos.library.dates` is the authority; the preview mirrors its rules so the dialog
 * can show "before -> after" while the user types).
 */
import { offsetAtInstant, offsetAtWall, parseLocal, toLocal } from './zones'

export const MIN_YEAR = 1900
export const MAX_YEAR = 2099
const MINUTE = 60_000
const MIN_MS = Date.UTC(MIN_YEAR, 0, 1)
const MAX_MS = Date.UTC(MAX_YEAR + 1, 0, 1)

export type DateEdit =
  /** One wall clock for all. `timeZone` null: each photo keeps its own offset. */
  | { mode: 'set'; local: string; timeZone: string | null }
  | { mode: 'shift'; days: number; hours: number; minutes: number }
  | { mode: 'zone'; timeZone: string; keep: 'wall' | 'instant' }
  | { mode: 'revert' }

/** The body of `POST /api/assets/dates` (without `assetIds`). */
export function toRequest(edit: DateEdit): Record<string, unknown> {
  if (edit.mode === 'set') {
    return { mode: 'set', takenAt: { local: edit.local, ...(edit.timeZone ? { timeZone: edit.timeZone } : {}) } }
  }
  if (edit.mode === 'shift') return { mode: 'shift', days: edit.days, hours: edit.hours, minutes: edit.minutes }
  if (edit.mode === 'zone') return { mode: 'zone', timeZone: edit.timeZone, keep: edit.keep }
  return { mode: 'revert' }
}

export type Taken = { local: string | null; tzOffsetMin: number | null }

export type Preview =
  | { ok: true; local: string; tzOffsetMin: number | null }
  | { ok: false; reason: 'noDate' | 'unknownInstant' | 'outOfRange' | 'noOriginal' }

const inRange = (ms: number) => ms >= MIN_MS && ms < MAX_MS

/** What an edit does to one photo's date. `original` is the extracted date, for a revert. */
export function previewEdit(current: Taken, edit: DateEdit, original?: Taken | null): Preview {
  if (edit.mode === 'revert') {
    return original?.local ? { ok: true, local: original.local, tzOffsetMin: original.tzOffsetMin } : { ok: false, reason: 'noOriginal' }
  }
  if (edit.mode === 'set') {
    const wall = parseLocal(edit.local)
    if (wall === null || !inRange(wall)) return { ok: false, reason: 'outOfRange' }
    const offset = edit.timeZone ? offsetAtWall(edit.timeZone, wall) : current.tzOffsetMin
    return { ok: true, local: toLocal(wall), tzOffsetMin: offset }
  }
  const wall = current.local ? parseLocal(current.local) : null
  if (wall === null) return { ok: false, reason: 'noDate' }
  if (edit.mode === 'shift') {
    const moved = wall + ((edit.days * 24 + edit.hours) * 60 + edit.minutes) * MINUTE
    return inRange(moved) ? { ok: true, local: toLocal(moved), tzOffsetMin: current.tzOffsetMin } : { ok: false, reason: 'outOfRange' }
  }
  if (edit.keep === 'wall') return { ok: true, local: toLocal(wall), tzOffsetMin: offsetAtWall(edit.timeZone, wall) }
  if (current.tzOffsetMin === null) return { ok: false, reason: 'unknownInstant' }
  const instant = wall - current.tzOffsetMin * MINUTE
  const offset = offsetAtInstant(edit.timeZone, instant)
  const moved = instant + offset * MINUTE
  return inRange(moved) ? { ok: true, local: toLocal(moved), tzOffsetMin: offset } : { ok: false, reason: 'outOfRange' }
}

/** The value of an `<input type="datetime-local">` (`YYYY-MM-DDTHH:MM`) from a wall clock. */
export const toInputValue = (local: string) => local.slice(0, 16)

/** A wall clock (`YYYY-MM-DDTHH:MM:SS`) from the input's value; null when it is empty or not a date. */
export function fromInputValue(value: string): string | null {
  const ms = parseLocal(value.length === 16 ? `${value}:00` : value)
  return ms === null ? null : toLocal(ms)
}

export type ShiftFields = { days: string; hours: string; minutes: string }

/** The shift the three number fields mean, or null when one is not a whole number or all are zero. */
export function parseShift(f: ShiftFields): { days: number; hours: number; minutes: number } | null {
  const parse = (s: string) => (s.trim() === '' ? 0 : /^[+-]?\d{1,7}$/.test(s.trim()) ? Number(s.trim()) : NaN)
  const days = parse(f.days)
  const hours = parse(f.hours)
  const minutes = parse(f.minutes)
  if ([days, hours, minutes].some(Number.isNaN)) return null
  if (days === 0 && hours === 0 && minutes === 0) return null
  // The server's bounds (about 100 years in each unit).
  if (Math.abs(days) > 36500 || Math.abs(hours) > 876000 || Math.abs(minutes) > 52560000) return null
  return { days, hours, minutes }
}
