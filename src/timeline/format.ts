/**
 * The timeline index payload of `POST /api/timeline/index` (OP-034; server/README.md, "Timeline index").
 *
 * Little-endian, a 32-byte header then one column per field, each aligned so it can be viewed as a typed array:
 *
 *   header   magic "OPTL", u16 version (1), u16 flags (0), u32 count n, u32 video count m, f64 sync token, 8 zero bytes
 *   ids      16 bytes x n      the UUID's bytes
 *   keys     f64 x n           the timeline key: microseconds since 1970-01-01T00:00 of the capture *wall clock*
 *   aspect   u16 x n           round(log2(width / height) * 4096) + 32768, clamped to 1..65535; 0 = unknown
 *   color    u16 x n           dominant colour, RGB565; 0 = unknown
 *   flags    u8 x n            FLAG_* below, preview code in bits 4-5
 *   (zero padding to a multiple of 4)
 *   video    u32 x m positions (ascending), then u32 x m durations in ms
 *
 * Items are in timeline order: key descending, then id descending (byte order, as Postgres compares UUIDs).
 */

export const MEDIA_TYPE = 'application/vnd.openphotos.timeline-index'
export const MAGIC = 0x4c54504f // "OPTL" read as a little-endian u32
export const VERSION = 1
export const HEADER_BYTES = 32

export const FLAG_VIDEO = 1 << 0
/** The viewer's own favorite; never set on another library's asset. */
export const FLAG_FAVORITE = 1 << 1
/** The file itself is a RAW. */
export const FLAG_RAW = 1 << 2
/** It has a live RAW+JPEG partner: the displayed JPEG of a pair carries a "RAW" badge. */
export const FLAG_PAIR = 1 << 3
export const PREVIEW_SHIFT = 4
/** The asset lives in another library (a shared album): no favorite, no trash. */
export const FLAG_FOREIGN = 1 << 6

export type PreviewState = 'pending' | 'ready' | 'failed' | 'unsupported'
const PREVIEW_STATES: PreviewState[] = ['pending', 'ready', 'failed', 'unsupported']

export const previewOf = (flags: number): PreviewState => PREVIEW_STATES[(flags >> PREVIEW_SHIFT) & 3]
export const previewCode = (state: PreviewState): number => PREVIEW_STATES.indexOf(state) << PREVIEW_SHIFT

export const ASPECT_SCALE = 4096
export const ASPECT_BIAS = 32768
export const US_PER_DAY = 86_400_000_000

/** The decoded aspect ratio (width / height), or null when the server did not know the size yet. */
export function aspectOf(q: number): number | null {
  return q === 0 ? null : 2 ** ((q - ASPECT_BIAS) / ASPECT_SCALE)
}

export function quantizeAspect(width: number | null | undefined, height: number | null | undefined): number {
  if (!width || !height || width <= 0 || height <= 0) return 0
  return Math.min(65535, Math.max(1, Math.round(Math.log2(width / height) * ASPECT_SCALE) + ASPECT_BIAS))
}

/** RGB565 to `#rrggbb`, or null for 0 (no colour). */
export function colorOf(rgb565: number): string | null {
  if (rgb565 === 0) return null
  const r = (rgb565 >> 11) & 31
  const g = (rgb565 >> 5) & 63
  const b = rgb565 & 31
  const hex = (v: number) => v.toString(16).padStart(2, '0')
  return `#${hex((r << 3) | (r >> 2))}${hex((g << 2) | (g >> 4))}${hex((b << 3) | (b >> 2))}`
}

/** `#rrggbb` to RGB565 (0 for none; black becomes 1, as on the server). */
export function rgb565Of(color: string | null | undefined): number {
  const m = color ? /^#?([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(color) : null
  if (!m) return 0
  const [r, g, b] = [m[1], m[2], m[3]].map((h) => parseInt(h, 16))
  return ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3) || 1
}

/**
 * A row's `sortKey` (or `takenAt.local`, or a date filter bound) to the index key. The value is a wall clock with no
 * zone, so it is read as if it were UTC: `Date.UTC` never applies the viewer's time zone.
 */
export function keyFromIso(value: string): number {
  const m = /^(-?\d{4,})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,6}))?)?)?$/.exec(value)
  if (!m) return Number.NaN
  const ms = Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]), Number(m[4] ?? 0), Number(m[5] ?? 0), Number(m[6] ?? 0))
  // Date.UTC maps years 0-99 to 1900-1999; the library has no such dates (anything before 1900 is refused).
  const micros = m[7] ? Number(m[7].padEnd(6, '0')) : 0
  return ms * 1000 + micros
}

// --- ids ------------------------------------------------------------------------------------------------------

const HEX: string[] = Array.from({ length: 256 }, (_, i) => i.toString(16).padStart(2, '0'))

/** 16 bytes at `offset` to the canonical UUID string. */
export function uuidAt(bytes: Uint8Array, offset: number): string {
  const h = (i: number) => HEX[bytes[offset + i]]
  return (
    h(0) + h(1) + h(2) + h(3) + '-' + h(4) + h(5) + '-' + h(6) + h(7) + '-' + h(8) + h(9) + '-' +
    h(10) + h(11) + h(12) + h(13) + h(14) + h(15)
  )
}

/** A UUID string to its 16 bytes (throws on anything else). */
export function uuidBytes(id: string, out: Uint8Array = new Uint8Array(16), offset = 0): Uint8Array {
  const hex = id.replace(/-/g, '')
  if (!/^[0-9a-f]{32}$/i.test(hex)) throw new Error(`not a UUID: ${id}`)
  for (let i = 0; i < 16; i++) out[offset + i] = parseInt(hex.slice(2 * i, 2 * i + 2), 16)
  return out
}

/** Compares two 16-byte ids as Postgres compares UUIDs (bytewise). */
export function compareIds(a: Uint8Array, aOffset: number, b: Uint8Array, bOffset: number): number {
  for (let i = 0; i < 16; i++) {
    const d = a[aOffset + i] - b[bOffset + i]
    if (d !== 0) return d
  }
  return 0
}

/** What the bento layout needs to know about an item besides its shape (`traitsOf`). */
export const TRAIT_FAVORITE = 1
export const TRAIT_VIDEO = 2
/** Picked by a hash of the id: one item in seven is a large bento tile. */
export const TRAIT_FEATURE = 4

/** The traits of an item from its flags and the 16 bytes of its id (FNV-1a, the same in every engine). */
export function traitsOf(flags: number, ids: Uint8Array, offset: number): number {
  let hash = 0x811c9dc5
  for (let i = 0; i < 16; i++) hash = Math.imul(hash ^ ids[offset + i], 0x01000193)
  return (
    (flags & FLAG_FAVORITE ? TRAIT_FAVORITE : 0) |
    (flags & FLAG_VIDEO ? TRAIT_VIDEO : 0) |
    ((hash >>> 0) % 7 === 0 ? TRAIT_FEATURE : 0)
  )
}

// --- payload --------------------------------------------------------------------------------------------------

/** The columns of a payload as views over its buffer (no copy). */
export type IndexColumns = {
  version: number
  count: number
  syncToken: number
  ids: Uint8Array
  keys: Float64Array
  aspects: Uint16Array
  colors: Uint16Array
  flags: Uint8Array
  videoPositions: Uint32Array
  videoDurations: Uint32Array
}

export class IndexFormatError extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'IndexFormatError'
  }
}

const align4 = (n: number) => (n + 3) & ~3

export function payloadSize(count: number, videos: number): number {
  return align4(HEADER_BYTES + 29 * count) + 8 * videos
}

/** Reads a payload. Throws `IndexFormatError` when it is not a version-1 index or its length is wrong. */
export function decodeIndex(buffer: ArrayBuffer): IndexColumns {
  if (buffer.byteLength < HEADER_BYTES) throw new IndexFormatError('short header')
  const view = new DataView(buffer)
  if (view.getUint32(0, true) !== MAGIC) throw new IndexFormatError('not a timeline index')
  const version = view.getUint16(4, true)
  if (version !== VERSION) throw new IndexFormatError(`unsupported version ${version}`)
  const count = view.getUint32(8, true)
  const videos = view.getUint32(12, true)
  const syncToken = view.getFloat64(16, true)
  if (buffer.byteLength !== payloadSize(count, videos)) throw new IndexFormatError('length does not match the header')
  let at = HEADER_BYTES
  const ids = new Uint8Array(buffer, at, 16 * count)
  at += 16 * count
  const keys = new Float64Array(buffer, at, count)
  at += 8 * count
  const aspects = new Uint16Array(buffer, at, count)
  at += 2 * count
  const colors = new Uint16Array(buffer, at, count)
  at += 2 * count
  const flags = new Uint8Array(buffer, at, count)
  at = align4(at + count)
  const videoPositions = new Uint32Array(buffer, at, videos)
  const videoDurations = new Uint32Array(buffer, at + 4 * videos, videos)
  return { version, count, syncToken, ids, keys, aspects, colors, flags, videoPositions, videoDurations }
}

/** One item, as the index holds it. */
export type IndexEntry = {
  id: string
  key: number
  aspect: number
  color: number
  flags: number
  /** Videos only (ms); 0 otherwise. */
  durationMs: number
}

/** Builds a payload (tests, and fixtures for the layout benchmark). `entries` must already be in timeline order. */
export function encodeIndex(entries: readonly IndexEntry[], syncToken = 0): ArrayBuffer {
  const count = entries.length
  const videos = entries.filter((e) => e.flags & FLAG_VIDEO).length
  const buffer = new ArrayBuffer(payloadSize(count, videos))
  const view = new DataView(buffer)
  view.setUint32(0, MAGIC, true)
  view.setUint16(4, VERSION, true)
  view.setUint32(8, count, true)
  view.setUint32(12, videos, true)
  view.setFloat64(16, syncToken, true)
  const c = decodeIndex(buffer)
  let v = 0
  entries.forEach((e, i) => {
    uuidBytes(e.id, c.ids, 16 * i)
    c.keys[i] = e.key
    c.aspects[i] = e.aspect
    c.colors[i] = e.color
    c.flags[i] = e.flags
    if (e.flags & FLAG_VIDEO) {
      c.videoPositions[v] = i
      c.videoDurations[v] = e.durationMs
      v++
    }
  })
  return buffer
}
