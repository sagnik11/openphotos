import { describe, expect, it } from 'vitest'
import { uuidFrom } from '../test/timeline'
import {
  aspectOf,
  colorOf,
  compareIds,
  decodeIndex,
  encodeIndex,
  FLAG_PAIR,
  FLAG_VIDEO,
  IndexFormatError,
  keyFromIso,
  payloadSize,
  previewCode,
  previewOf,
  quantizeAspect,
  rgb565Of,
  uuidAt,
  uuidBytes,
  type IndexEntry,
} from './format'
import { entryFromRow, TimelineIndexStore } from './indexStore'
import type { AssetRow } from '../store/api'

const entries: IndexEntry[] = [
  { id: uuidFrom(3), key: keyFromIso('2024-12-14T23:30:00.123456'), aspect: quantizeAspect(3, 2), color: 0x1234, flags: 0, durationMs: 0 },
  { id: uuidFrom(2), key: keyFromIso('2024-12-14T08:00:00'), aspect: 0, color: 0, flags: FLAG_VIDEO, durationMs: 61_500 },
  { id: uuidFrom(1), key: keyFromIso('1890-06-01T12:00:00.000250'), aspect: quantizeAspect(1, 2), color: 1, flags: FLAG_PAIR, durationMs: 0 },
]

describe('timeline index format', () => {
  it('round-trips every column, with videos in the sparse table', () => {
    const buffer = encodeIndex(entries, 2 ** 40)
    expect(buffer.byteLength).toBe(payloadSize(3, 1))
    expect(buffer.byteLength).toBe(32 + 29 * 3 + 1 + 8) // padded to 4 before the video table
    const c = decodeIndex(buffer)
    expect(c.count).toBe(3)
    expect(c.syncToken).toBe(2 ** 40)
    expect(Array.from(c.keys)).toEqual(entries.map((e) => e.key))
    expect(Array.from(c.videoPositions)).toEqual([1])
    expect(Array.from(c.videoDurations)).toEqual([61_500])
    const store = TimelineIndexStore.fromPayload(buffer)
    expect([0, 1, 2].map((i) => store.entryAt(i))).toEqual(entries)
  })

  it('refuses what is not a version-1 index of the right length', () => {
    const buffer = encodeIndex(entries)
    expect(() => decodeIndex(buffer.slice(0, 31))).toThrow(IndexFormatError)
    expect(() => decodeIndex(buffer.slice(0, buffer.byteLength - 1))).toThrow(/length/)
    const wrongMagic = buffer.slice(0)
    new DataView(wrongMagic).setUint8(0, 0)
    expect(() => decodeIndex(wrongMagic)).toThrow(/not a timeline index/)
    const v2 = buffer.slice(0)
    new DataView(v2).setUint16(4, 2, true)
    expect(() => decodeIndex(v2)).toThrow(/version 2/)
  })

  it('reads keys as wall clocks, to the microsecond, never in the local zone', () => {
    expect(keyFromIso('1970-01-01T00:00:00')).toBe(0)
    expect(keyFromIso('1970-01-01T00:00:00.000001')).toBe(1)
    expect(keyFromIso('2024-12-14T23:30:00.5')).toBe(Date.UTC(2024, 11, 14, 23, 30) * 1000 + 500_000)
    expect(keyFromIso('2024-12-14')).toBe(Date.UTC(2024, 11, 14) * 1000)
    expect(keyFromIso('1969-12-31T23:59:59.999999')).toBe(-1)
    expect(keyFromIso('not a date')).toBeNaN()
    // Microseconds since 1970 stay exact in a float64 from 1685 to 2255 (2^53 us either side).
    expect(Number.isSafeInteger(keyFromIso('2254-12-31T23:59:59.999999'))).toBe(true)
    expect(Number.isSafeInteger(keyFromIso('1686-01-01T00:00:00.000001'))).toBe(true)
  })

  it('quantises aspect ratios like the server', () => {
    expect(quantizeAspect(1, 1)).toBe(32768)
    expect(quantizeAspect(6000, 4000)).toBe(35164) // openphotos.library.timeline.quantize_aspect(6000, 4000)
    expect(quantizeAspect(null, 4)).toBe(0)
    expect(quantizeAspect(1e6, 1)).toBe(65535)
    expect(aspectOf(0)).toBeNull()
    for (const r of [1.5, 2 / 3, 16 / 9, 9 / 19.5, 6, 0.1]) expect(Math.abs(aspectOf(quantizeAspect(r * 1e4, 1e4))! / r - 1)).toBeLessThan(1e-4)
  })

  it('converts colours and preview states', () => {
    expect(colorOf(0)).toBeNull()
    expect(colorOf(0xffff)).toBe('#ffffff')
    expect(rgb565Of('#ffffff')).toBe(0xffff)
    expect(rgb565Of('#000000')).toBe(1) // black is not "no colour"
    expect(rgb565Of(null)).toBe(0)
    expect(rgb565Of('#804020')).toBe(((0x80 >> 3) << 11) | ((0x40 >> 2) << 5) | (0x20 >> 3))
    for (const state of ['pending', 'ready', 'failed', 'unsupported'] as const) expect(previewOf(previewCode(state) | FLAG_VIDEO)).toBe(state)
  })

  it('converts and orders ids as Postgres does', () => {
    const id = '0194f0e2-7b3c-7def-8123-456789abcdef'
    const bytes = uuidBytes(id)
    expect(uuidAt(bytes, 0)).toBe(id)
    expect(() => uuidBytes('nope')).toThrow()
    const a = uuidBytes(uuidFrom(0x100))
    const b = uuidBytes(uuidFrom(0xff))
    expect(compareIds(a, 0, b, 0)).toBeGreaterThan(0)
  })

  it('makes an entry from a library row', () => {
    const row = {
      id: uuidFrom(9),
      kind: 'video',
      isRaw: false,
      pair: { id: uuidFrom(10), fileName: 'x.NEF', mime: 'image/x-nikon-nef', isRaw: true, original: null },
      sortKey: '2024-12-14T23:30:00.000000',
      width: 1920,
      height: 1080,
      durationMs: 5000,
      color: '#000000',
      favorite: true,
      previewStatus: 'ready',
    } as AssetRow
    const entry = entryFromRow(row)
    expect(entry).toEqual({
      id: uuidFrom(9),
      key: keyFromIso('2024-12-14T23:30:00'),
      aspect: quantizeAspect(16, 9),
      color: 1,
      flags: FLAG_VIDEO | (1 << 1) | FLAG_PAIR | previewCode('ready'),
      durationMs: 5000,
    })
    expect(entryFromRow(row, true).flags & (1 << 1)).toBe(0) // a foreign favorite is not shown
  })
})

describe('index store edits', () => {
  it('inserts in order, finds, updates and removes, growing as needed', () => {
    const store = new TimelineIndexStore()
    const made: IndexEntry[] = []
    for (let i = 0; i < 200; i++) {
      const e: IndexEntry = { id: uuidFrom(1000 + i), key: (i % 50) * 1e9, aspect: 30000 + i, color: i, flags: 0, durationMs: 0 }
      made.push(e)
      store.insert(store.insertPosition(e.key, e.id), e)
    }
    expect(store.count).toBe(200)
    const sorted = made.slice().sort((a, b) => b.key - a.key || (a.id < b.id ? 1 : -1))
    expect(Array.from({ length: 200 }, (_, i) => store.idAt(i))).toEqual(sorted.map((e) => e.id))
    const target = sorted[123]
    expect(store.indexOf(target.id)).toBe(123)
    expect(store.indexOf(uuidFrom(1))).toBe(-1)
    store.set(123, { ...target, aspect: 1 })
    expect(store.entryAt(123).aspect).toBe(1)
    store.removeAt(0)
    expect(store.indexOf(target.id)).toBe(122)
    expect(store.layoutColumns().keys.length).toBe(199)
    expect(() => store.removeAt(199)).toThrow(RangeError)
  })
})
