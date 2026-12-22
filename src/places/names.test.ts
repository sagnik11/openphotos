import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'
import { GEONAMES } from './credit'
import { answersTo, degreesText, formatDates, formatDistance, fullPlaceName, parseDegrees, parsePair, placeName, placeParents } from './names'
import { pickerState, settled, typed } from './position'

const goa = { name: 'Goa', customName: null }
const india = { name: 'India', customName: null }

describe('names', () => {
  it('uses the name the user gave, and says what a place is in', () => {
    expect(placeName({ name: 'Palolem', customName: 'The beach' })).toBe('The beach')
    expect(fullPlaceName({ name: 'Palolem', region: goa, country: india })).toBe('Palolem, Goa, India')
    expect(fullPlaceName({ name: 'India', region: null, country: null })).toBe('India')
    // Paris, Paris, France.
    expect(placeParents({ name: 'Paris', region: { name: 'Paris' }, country: { name: 'France' } })).toBe('France')
  })

  it('finds a place without its accents, by either name', () => {
    expect(answersTo({ name: 'Île-de-France' }, ' ile ')).toBe(true)
    expect(answersTo({ name: 'Palolem', customName: 'Beach' }, 'palo')).toBe(true)
    expect(answersTo({ name: 'Palolem', customName: 'Beach' }, 'BEA')).toBe(true)
    expect(answersTo({ name: 'Goa' }, 'paris')).toBe(false)
  })

  it('writes dates as a range, a single day once, and nothing without dates', () => {
    expect(formatDates('2024-12-12T09:00:00', '2024-12-12T18:00:00')).toBe('Dec 12, 2024')
    expect(formatDates('2024-12-12T09:00:00', '2024-12-19T18:00:00').replace(/\s/g, ' ')).toBe('Dec 12 – 19, 2024')
    expect(formatDates(null, null)).toBe('')
  })

  it('writes distances in metres and kilometres', () => {
    expect(formatDistance(200)).toBe('200 m')
    expect(formatDistance(1500)).toBe('1.5 km')
    expect(formatDistance(58_240)).toBe('58 km')
  })
})

describe('coordinates', () => {
  it.each([
    ['15.01', 90, 15.01],
    ['-33,8568', 90, -33.8568],
    ['−33.8568°', 90, -33.8568],
    ['91', 90, null],
    ['91', 180, 91],
    ['181', 180, null],
    ['', 90, null],
    ['15 N', 90, null],
    ['1e1', 90, null],
  ] as const)('reads %s (up to %d)', (text, limit, expected) => {
    expect(parseDegrees(text, limit)).toBe(expected)
  })

  it.each([
    ['15.0100, 74.0232', { lat: 15.01, lon: 74.0232 }],
    ['15.01,74.0232', { lat: 15.01, lon: 74.0232 }],
    ['15,01; 74,0232', { lat: 15.01, lon: 74.0232 }],
    ['-33.8568 151.2153', { lat: -33.8568, lon: 151.2153 }],
    // One number with a decimal comma is not a pair.
    ['15,01', null],
    ['100.0, 74.0', null],
    ['Goa, India', null],
  ])('reads the pair %s', (text, expected) => {
    expect(parsePair(text)).toEqual(expected)
  })

  it('keeps the fields and the position in step', () => {
    expect(degreesText(74.02320000001)).toBe('74.0232')
    const empty = pickerState(null)
    const half = typed(empty, 'lat', '15.01')
    expect(half).toEqual({ lat: '15.01', lon: '', value: null })
    expect(typed(half, 'lon', '74')).toEqual({ lat: '15.01', lon: '74', value: { lat: 15.01, lon: 74 } })
    expect(typed(empty, 'lon', '15.01, 74.0232').value).toEqual({ lat: 15.01, lon: 74.0232 })
    expect(typed(pickerState({ lat: 1, lon: 2 }), 'lat', 'x').value).toBeNull()
  })

  it('a pair typed letter by letter stays in its field until that is left', () => {
    let state = pickerState(null)
    const text = '15.01, 74.0232'
    for (let i = 1; i <= text.length; i++) state = typed(state, 'lat', text.slice(0, i))
    expect(state).toEqual({ lat: text, lon: '', value: { lat: 15.01, lon: 74.0232 } })
    expect(settled(state)).toEqual({ lat: '15.01', lon: '74.0232', value: { lat: 15.01, lon: 74.0232 } })
    const plain = pickerState({ lat: 1, lon: 2 })
    expect(settled(plain)).toBe(plain)
  })
})

it('the credit is the one of the data the server ships', () => {
  const data = JSON.parse(readFileSync('server/assets/places/places.json', 'utf8')) as Record<string, string>
  expect(GEONAMES).toEqual({ text: data.attribution, url: data.attributionUrl, license: data.license, licenseUrl: data.licenseUrl })
})
