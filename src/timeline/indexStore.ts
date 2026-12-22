/**
 * The timeline index in memory on the main thread: growable columns over the payload's fields, in timeline order,
 * with the edits the change feed needs (insert, remove, update one item). The main thread reads ids, colours and
 * flags from here to request rows and thumbnails and to draw placeholders; the layout worker has its own copy of the
 * keys and aspects and is told about each edit as a `PatchOp`.
 */
import type { AssetRow } from '../store/api'
import {
  compareIds,
  decodeIndex,
  FLAG_FAVORITE,
  FLAG_FOREIGN,
  FLAG_PAIR,
  FLAG_RAW,
  FLAG_VIDEO,
  keyFromIso,
  previewCode,
  quantizeAspect,
  rgb565Of,
  traitsOf,
  uuidAt,
  uuidBytes,
  type IndexEntry,
} from './format'

const MIN_CAPACITY = 64

export class TimelineIndexStore {
  count = 0
  syncToken: number
  private capacity: number
  ids: Uint8Array
  keys: Float64Array
  aspects: Uint16Array
  colors: Uint16Array
  flags: Uint8Array
  durations: Uint32Array
  private scratch = new Uint8Array(16)

  constructor(capacity = MIN_CAPACITY, syncToken = 0) {
    this.capacity = Math.max(MIN_CAPACITY, capacity)
    this.syncToken = syncToken
    this.ids = new Uint8Array(16 * this.capacity)
    this.keys = new Float64Array(this.capacity)
    this.aspects = new Uint16Array(this.capacity)
    this.colors = new Uint16Array(this.capacity)
    this.flags = new Uint8Array(this.capacity)
    this.durations = new Uint32Array(this.capacity)
  }

  /** Reads a payload of `POST /api/timeline/index` (see `format.ts`). */
  static fromPayload(buffer: ArrayBuffer): TimelineIndexStore {
    const c = decodeIndex(buffer)
    const store = new TimelineIndexStore(c.count + (c.count >> 4), c.syncToken)
    store.count = c.count
    store.ids.set(c.ids)
    store.keys.set(c.keys)
    store.aspects.set(c.aspects)
    store.colors.set(c.colors)
    store.flags.set(c.flags)
    for (let v = 0; v < c.videoPositions.length; v++) store.durations[c.videoPositions[v]] = c.videoDurations[v]
    return store
  }

  /** The columns the layout worker needs, as views (copy before handing them over). */
  layoutColumns(): { keys: Float64Array; aspects: Uint16Array; traits: Uint8Array } {
    const traits = new Uint8Array(this.count)
    for (let i = 0; i < this.count; i++) traits[i] = this.traitsAt(i)
    return { keys: this.keys.subarray(0, this.count), aspects: this.aspects.subarray(0, this.count), traits }
  }

  /** What the bento layout takes besides the shape (`traitsOf`). */
  traitsAt(position: number): number {
    return traitsOf(this.flags[position], this.ids, 16 * position)
  }

  idAt(position: number): string {
    return uuidAt(this.ids, 16 * position)
  }

  entryAt(position: number): IndexEntry {
    return {
      id: this.idAt(position),
      key: this.keys[position],
      aspect: this.aspects[position],
      color: this.colors[position],
      flags: this.flags[position],
      durationMs: this.durations[position],
    }
  }

  /** Position of an id, or -1. A linear scan over the id bytes: well under a millisecond at 100 000. */
  indexOf(id: string): number {
    const target = uuidBytes(id, this.scratch)
    const ids = this.ids
    const b0 = target[0]
    const b15 = target[15]
    for (let i = 0, at = 0; i < this.count; i++, at += 16) {
      if (ids[at] === b0 && ids[at + 15] === b15 && compareIds(ids, at, target, 0) === 0) return i
    }
    return -1
  }

  /** Where an item with this key and id belongs: key descending, then id descending. */
  insertPosition(key: number, id: string): number {
    const idBytes = uuidBytes(id, this.scratch)
    let lo = 0
    let hi = this.count
    while (lo < hi) {
      const mid = (lo + hi) >> 1
      const k = this.keys[mid]
      // Does `mid` come before the new item?
      const before = k > key || (k === key && compareIds(this.ids, 16 * mid, idBytes, 0) > 0)
      if (before) lo = mid + 1
      else hi = mid
    }
    return lo
  }

  insert(position: number, entry: IndexEntry) {
    if (position < 0 || position > this.count) throw new RangeError(`position ${position} out of range`)
    if (this.count === this.capacity) this.grow()
    const n = this.count
    this.ids.copyWithin(16 * (position + 1), 16 * position, 16 * n)
    for (const column of [this.keys, this.aspects, this.colors, this.flags, this.durations]) {
      column.copyWithin(position + 1, position, n)
    }
    this.count++
    this.set(position, entry)
  }

  removeAt(position: number) {
    if (position < 0 || position >= this.count) throw new RangeError(`position ${position} out of range`)
    const n = this.count
    this.ids.copyWithin(16 * position, 16 * (position + 1), 16 * n)
    for (const column of [this.keys, this.aspects, this.colors, this.flags, this.durations]) {
      column.copyWithin(position, position + 1, n)
    }
    this.count--
  }

  /**
   * Removes every item whose id is in `ids`, in one pass (a whole selection trashed). Returns the removed positions,
   * highest first: as patch operations each is still right after the ones before it.
   */
  removeIds(ids: ReadonlySet<string>): number[] {
    const removed: number[] = []
    let out = 0
    for (let i = 0; i < this.count; i++) {
      if (ids.has(this.idAt(i))) {
        removed.push(i)
        continue
      }
      if (out !== i) {
        this.ids.copyWithin(16 * out, 16 * i, 16 * i + 16)
        this.keys[out] = this.keys[i]
        this.aspects[out] = this.aspects[i]
        this.colors[out] = this.colors[i]
        this.flags[out] = this.flags[i]
        this.durations[out] = this.durations[i]
      }
      out++
    }
    this.count = out
    return removed.reverse()
  }

  set(position: number, entry: IndexEntry) {
    uuidBytes(entry.id, this.ids, 16 * position)
    this.keys[position] = entry.key
    this.aspects[position] = entry.aspect
    this.colors[position] = entry.color
    this.flags[position] = entry.flags
    this.durations[position] = entry.durationMs
  }

  private grow() {
    const capacity = this.capacity * 2
    const grown = new TimelineIndexStore(capacity, this.syncToken)
    grown.ids.set(this.ids)
    grown.keys.set(this.keys)
    grown.aspects.set(this.aspects)
    grown.colors.set(this.colors)
    grown.flags.set(this.flags)
    grown.durations.set(this.durations)
    this.capacity = capacity
    this.ids = grown.ids
    this.keys = grown.keys
    this.aspects = grown.aspects
    this.colors = grown.colors
    this.flags = grown.flags
    this.durations = grown.durations
  }
}

/** An index entry from a library row (the change feed), as the server would have encoded it. */
export function entryFromRow(row: AssetRow, foreign = false): IndexEntry {
  let flags = previewCode(row.previewStatus)
  if (row.kind === 'video') flags |= FLAG_VIDEO
  if (row.favorite && !foreign) flags |= FLAG_FAVORITE
  if (row.isRaw) flags |= FLAG_RAW
  if (row.pair) flags |= FLAG_PAIR
  if (foreign) flags |= FLAG_FOREIGN
  return {
    id: row.id,
    key: keyFromIso(row.sortKey),
    aspect: quantizeAspect(row.width, row.height),
    color: rgb565Of(row.color),
    flags,
    durationMs: row.kind === 'video' ? Math.max(0, row.durationMs ?? 0) : 0,
  }
}
