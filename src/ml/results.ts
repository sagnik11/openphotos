/**
 * What `POST /api/search` found, as a list the timeline can show: best first, in two groups ("Best matches" and
 * "Weaker matches") instead of by date. It holds ids, shapes and capture times like any timeline index; the rows are in
 * the store. It is never asked for again on its own: it loses what leaves the library and takes it back on an Undo.
 */
import { entryFromRow, TimelineIndexStore } from '../timeline/indexStore'
import { keyFromIso } from '../timeline/format'
import { TimelineIndexLoader, type TimelineFilter } from '../timeline/indexLoader'
import type { SearchAnswer, SearchItem } from './types'

/** Group keys years apart: the two groups stay two whether the layout is by day, month or year. */
const BEST = keyFromIso('2001-01-01T00:00:00')
const WEAKER = keyFromIso('2000-01-01T00:00:00')

class RankedIndex extends TimelineIndexStore {
  private readonly weak: ReadonlySet<string>

  constructor(items: readonly SearchItem[], weak: ReadonlySet<string>) {
    super(items.length)
    this.weak = weak
    for (const { asset } of items) this.insert(this.count, entryFromRow(asset, asset.mine === false))
  }

  /** The layout groups by match; the snapshot keeps the capture times, which name the tiles. */
  override layoutColumns() {
    const columns = super.layoutColumns()
    const keys = new Float64Array(this.count)
    for (let i = 0; i < this.count; i++) keys[i] = this.weak.has(this.idAt(i)) ? WEAKER : BEST
    return { ...columns, keys }
  }
}

export class ResultsLoader extends TimelineIndexLoader {
  readonly answer: Omit<SearchAnswer, 'items'>
  /** When the answer came. */
  readonly at = Date.now()
  readonly weak: ReadonlySet<string>
  private readonly items: SearchItem[]
  private readonly gone = new Set<string>()

  constructor(filter: TimelineFilter, { items, ...answer }: SearchAnswer) {
    super({ filter, events: null })
    this.answer = answer
    this.weak = new Set(items.filter((i) => i.match === 'weak').map((i) => i.asset.id))
    // The server lists them in this order already; the groups must each be one run.
    this.items = [...items.filter((i) => i.match !== 'weak'), ...items.filter((i) => i.match === 'weak')]
    this.index = new RankedIndex(this.items, this.weak)
  }

  override load(): Promise<TimelineIndexStore> {
    return Promise.resolve(this.index!)
  }

  override removeIds(ids: Iterable<string>) {
    const list = [...ids]
    for (const id of list) this.gone.add(id)
    super.removeIds(list)
  }

  /** Photos that left are back in the library (all of them, without ids). */
  bringBack(ids: Iterable<string> = [...this.gone]) {
    let back = false
    for (const id of ids) back = this.gone.delete(id) || back
    if (!back) return
    this.index = new RankedIndex(this.items.filter((i) => !this.gone.has(i.asset.id)), this.weak)
    this.emit({ type: 'reset', index: this.index })
  }

  /** Changes of the library do not reorder what was found; only a removal that failed is undone. */
  override schedule(kind: 'sync' | 'refetch') {
    if (kind === 'refetch') this.bringBack()
  }
}

/** Nothing yet: what a page shows while it has no list to show in the meantime. */
export const NO_RESULTS = new ResultsLoader({}, { items: [], indexed: 0, total: 0, ready: true })
