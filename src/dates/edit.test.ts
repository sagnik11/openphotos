import { describe, expect, it } from 'vitest'
import { fromInputValue, parseShift, previewEdit, toInputValue, toRequest } from './edit'
import { formatOffset, offsetAtInstant, offsetAtWall, parseLocal, timeZones, toLocal } from './zones'

const summer = Date.UTC(2024, 6, 15, 12, 0)

describe('zones', () => {
  it('reads the offset of a zone at an instant, daylight saving included', () => {
    expect(offsetAtInstant('Europe/Berlin', Date.UTC(2024, 0, 15, 12))).toBe(60)
    expect(offsetAtInstant('Europe/Berlin', summer)).toBe(120)
    expect(offsetAtInstant('Asia/Kolkata', summer)).toBe(330)
    expect(offsetAtInstant('America/New_York', Date.UTC(2024, 10, 3, 6, 30))).toBe(-300)
  })

  it('resolves a wall clock like the server: a gap and a repeated hour take the offset before the change', () => {
    expect(offsetAtWall('Europe/Berlin', Date.UTC(2024, 6, 15, 12))).toBe(120)
    expect(offsetAtWall('Europe/Berlin', Date.UTC(2024, 2, 31, 2, 30))).toBe(60) // does not exist
    expect(offsetAtWall('Europe/Berlin', Date.UTC(2024, 9, 27, 2, 30))).toBe(120) // happens twice
    expect(offsetAtWall('America/New_York', Date.UTC(2024, 10, 3, 1, 30))).toBe(-240)
  })

  it('formats offsets, parses wall clocks and lists zones', () => {
    expect(formatOffset(330)).toBe('UTC+05:30')
    expect(formatOffset(-480)).toBe('UTC-08:00')
    expect(formatOffset(0)).toBe('UTC')
    expect(parseLocal('2023-02-31T10:00:00')).toBeNull()
    expect(toLocal(parseLocal('2023-07-14T10:02')!)).toBe('2023-07-14T10:02:00')
    expect(timeZones()).toContain('UTC')
    expect(timeZones()).toContain('Europe/Berlin')
  })
})

describe('previewEdit', () => {
  const cur = { local: '2023-07-14T10:02:00', tzOffsetMin: 120 }

  it('sets a date, keeping the photo own zone unless one is given', () => {
    expect(previewEdit(cur, { mode: 'set', local: '2020-01-02T03:04:05', timeZone: null })).toEqual({ ok: true, local: '2020-01-02T03:04:05', tzOffsetMin: 120 })
    expect(previewEdit(cur, { mode: 'set', local: '2024-01-15T12:00:00', timeZone: 'Europe/Berlin' })).toEqual({ ok: true, local: '2024-01-15T12:00:00', tzOffsetMin: 60 })
    expect(previewEdit(cur, { mode: 'set', local: '1850-01-01T00:00:00', timeZone: null })).toEqual({ ok: false, reason: 'outOfRange' })
  })

  it('shifts the wall clock by days, hours and minutes (a camera clock one hour wrong)', () => {
    expect(previewEdit(cur, { mode: 'shift', days: 0, hours: 1, minutes: 0 })).toEqual({ ok: true, local: '2023-07-14T11:02:00', tzOffsetMin: 120 })
    expect(previewEdit(cur, { mode: 'shift', days: -1, hours: -1, minutes: -2 })).toEqual({ ok: true, local: '2023-07-13T09:00:00', tzOffsetMin: 120 })
    // Wall-clock arithmetic across a daylight-saving change: 01:30 plus an hour is 02:30 on the wall.
    expect(previewEdit({ local: '2024-03-31T01:30:00', tzOffsetMin: 60 }, { mode: 'shift', days: 0, hours: 1, minutes: 0 })).toMatchObject({ local: '2024-03-31T02:30:00' })
    expect(previewEdit({ local: null, tzOffsetMin: null }, { mode: 'shift', days: 0, hours: 1, minutes: 0 })).toEqual({ ok: false, reason: 'noDate' })
    expect(previewEdit({ local: '2099-12-31T23:30:00', tzOffsetMin: 0 }, { mode: 'shift', days: 0, hours: 1, minutes: 0 })).toEqual({ ok: false, reason: 'outOfRange' })
  })

  it('changes the zone keeping the wall clock or the moment', () => {
    expect(previewEdit(cur, { mode: 'zone', timeZone: 'Asia/Kolkata', keep: 'wall' })).toEqual({ ok: true, local: '2023-07-14T10:02:00', tzOffsetMin: 330 })
    expect(previewEdit(cur, { mode: 'zone', timeZone: 'Asia/Kolkata', keep: 'instant' })).toEqual({ ok: true, local: '2023-07-14T13:32:00', tzOffsetMin: 330 })
    expect(previewEdit({ local: '2023-07-14T10:02:00', tzOffsetMin: null }, { mode: 'zone', timeZone: 'Asia/Kolkata', keep: 'instant' })).toEqual({ ok: false, reason: 'unknownInstant' })
    // One zone, two seasons: the offset follows the date.
    expect(previewEdit({ local: '2024-01-15T12:00:00', tzOffsetMin: 0 }, { mode: 'zone', timeZone: 'America/New_York', keep: 'instant' })).toEqual({ ok: true, local: '2024-01-15T07:00:00', tzOffsetMin: -300 })
    expect(previewEdit({ local: '2024-07-15T12:00:00', tzOffsetMin: 0 }, { mode: 'zone', timeZone: 'America/New_York', keep: 'instant' })).toEqual({ ok: true, local: '2024-07-15T08:00:00', tzOffsetMin: -240 })
  })

  it('reverts to the original when it is known', () => {
    const original = { local: '2020-01-01T00:00:00', tzOffsetMin: 0 }
    expect(previewEdit(cur, { mode: 'revert' }, original)).toEqual({ ok: true, ...original })
    expect(previewEdit(cur, { mode: 'revert' }, null)).toEqual({ ok: false, reason: 'noOriginal' })
  })
})

describe('request and fields', () => {
  it('builds the bulk bodies', () => {
    expect(toRequest({ mode: 'set', local: '2022-02-02T02:02:00', timeZone: null })).toEqual({ mode: 'set', takenAt: { local: '2022-02-02T02:02:00' } })
    expect(toRequest({ mode: 'set', local: '2022-02-02T02:02:00', timeZone: 'UTC' })).toEqual({ mode: 'set', takenAt: { local: '2022-02-02T02:02:00', timeZone: 'UTC' } })
    expect(toRequest({ mode: 'shift', days: 1, hours: -2, minutes: 3 })).toEqual({ mode: 'shift', days: 1, hours: -2, minutes: 3 })
    expect(toRequest({ mode: 'zone', timeZone: 'UTC', keep: 'wall' })).toEqual({ mode: 'zone', timeZone: 'UTC', keep: 'wall' })
    expect(toRequest({ mode: 'revert' })).toEqual({ mode: 'revert' })
  })

  it('converts the datetime-local value and validates the shift fields', () => {
    expect(toInputValue('2023-07-14T10:02:33')).toBe('2023-07-14T10:02')
    expect(fromInputValue('2023-07-14T10:02')).toBe('2023-07-14T10:02:00')
    expect(fromInputValue('')).toBeNull()
    expect(parseShift({ days: '', hours: '-1', minutes: '' })).toEqual({ days: 0, hours: -1, minutes: 0 })
    expect(parseShift({ days: '', hours: '', minutes: '' })).toBeNull()
    expect(parseShift({ days: '1.5', hours: '', minutes: '' })).toBeNull()
    expect(parseShift({ days: '99999', hours: '', minutes: '' })).toBeNull()
  })
})
