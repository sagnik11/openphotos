/**
 * What the timeline renders from (OP-035): a copy of the index's per-item columns taken when a layout was asked for,
 * paired with that layout. The live index changes the moment a patch arrives, while its layout comes back from the
 * worker a few milliseconds later; rendering the old layout with the new index would put the wrong photo in a tile
 * for a frame. Copying the columns is a memcpy (about 3 MB at 100 000 items); the id strings, the full order and the
 * id-to-position map are made only when something asks (the selection, the viewer).
 */
import { compareIds, FLAG_FAVORITE, FLAG_FOREIGN, uuidAt, uuidBytes } from './format'
import type { TimelineIndexStore } from './indexStore'

export class TimelineSnapshot {
  readonly count: number
  readonly keys: Float64Array
  readonly colors: Uint16Array
  readonly flags: Uint8Array
  readonly durations: Uint32Array
  private readonly ids: Uint8Array
  private all: string[] | null = null
  private positions: Map<string, number> | null = null
  private readonly scratch = new Uint8Array(16)

  constructor(ids: Uint8Array, keys: Float64Array, colors: Uint16Array, flags: Uint8Array, durations: Uint32Array) {
    this.count = keys.length
    this.ids = ids
    this.keys = keys
    this.colors = colors
    this.flags = flags
    this.durations = durations
  }

  static of(index: TimelineIndexStore): TimelineSnapshot {
    const n = index.count
    return new TimelineSnapshot(
      index.ids.slice(0, 16 * n),
      index.keys.slice(0, n),
      index.colors.slice(0, n),
      index.flags.slice(0, n),
      index.durations.slice(0, n),
    )
  }

  static empty(): TimelineSnapshot {
    return new TimelineSnapshot(new Uint8Array(0), new Float64Array(0), new Uint16Array(0), new Uint8Array(0), new Uint32Array(0))
  }

  idAt(position: number): string {
    return this.all ? this.all[position] : uuidAt(this.ids, 16 * position)
  }

  /** Every id in timeline order (made once, on first use). */
  order(): string[] {
    if (!this.all) {
      const all = new Array<string>(this.count)
      for (let i = 0; i < this.count; i++) all[i] = uuidAt(this.ids, 16 * i)
      this.all = all
    }
    return this.all
  }

  /** The position of an id, or -1. A scan of the id bytes for one lookup; a map once there are many. */
  find(id: string): number {
    if (this.positions) return this.positions.get(id) ?? -1
    let target: Uint8Array
    try {
      target = uuidBytes(id, this.scratch)
    } catch {
      return -1
    }
    const ids = this.ids
    for (let i = 0, at = 0; i < this.count; i++, at += 16) {
      if (ids[at] === target[0] && ids[at + 15] === target[15] && compareIds(ids, at, target, 0) === 0) return i
    }
    return -1
  }

  /** The position of each of many ids (the selection's flags): builds the map on first use. */
  positionOf(id: string): number {
    if (!this.positions) {
      const order = this.order()
      const map = new Map<string, number>()
      for (let i = 0; i < order.length; i++) map.set(order[i], i)
      this.positions = map
    }
    return this.positions.get(id) ?? -1
  }

  isForeign(position: number): boolean {
    return (this.flags[position] & FLAG_FOREIGN) !== 0
  }

  isFavorite(position: number): boolean {
    return (this.flags[position] & FLAG_FAVORITE) !== 0
  }
}
