/**
 * What `POST /api/search` found, as a list the timeline can show: best first, in groups ("Best matches", "Text in
 * photo" and "Weaker matches") instead of by date. It holds ids, shapes and capture times like any timeline index; the rows are in
 * the store. It is never asked for again on its own: it loses what leaves the library and takes it back on an Undo.
 */
import { entryFromRow, TimelineIndexStore } from '../timeline/indexStore'
import { keyFromIso } from '../timeline/format'
import { TimelineIndexLoader, type TimelineFilter } from '../timeline/indexLoader'
import { mlState } from './state'
import type { SearchAnswer, SearchItem } from './types'

export type ResultGroup = 'best' | 'text' | 'weaker'

const GROUPS: readonly ResultGroup[] = ['best', 'text', 'weaker']
/** Group keys years apart: the groups stay apart whether the layout is by day, month or year. */
const KEYS: Record<ResultGroup, number> = {
  best: keyFromIso('2002-01-01T00:00:00'),
  text: keyFromIso('2001-01-01T00:00:00'),
  weaker: keyFromIso('2000-01-01T00:00:00'),
}
const groupOf = ({ match }: SearchItem): ResultGroup => (match === 'text' ? 'text' : match === 'weak' ? 'weaker' : 'best')

class RankedIndex extends TimelineIndexStore {
  private readonly groups: ReadonlyMap<string, ResultGroup>

  constructor(items: readonly SearchItem[], groups: ReadonlyMap<string, ResultGroup>) {
    super(items.length)
    this.groups = groups
    for (const { asset } of items) this.insert(this.count, entryFromRow(asset, asset.mine === false))
  }

  /** The layout groups by match; the snapshot keeps the capture times, which name the tiles. */
  override layoutColumns() {
    const columns = super.layoutColumns()
    const keys = new Float64Array(this.count)
    for (let i = 0; i < this.count; i++) keys[i] = KEYS[this.groups.get(this.idAt(i)) ?? 'best']
    return { ...columns, keys }
  }
}

export class ResultsLoader extends TimelineIndexLoader {
  readonly answer: Omit<SearchAnswer, 'items'>
  /** When the answer came. */
  readonly at = Date.now()
  /** Of how many photos the text had been read by then. */
  readonly textsRead = mlState.get().answer?.text?.done ?? 0
  /** Which group each photo is in. */
  readonly groups: ReadonlyMap<string, ResultGroup>
  private readonly items: SearchItem[]
  private readonly gone = new Set<string>()

  constructor(filter: TimelineFilter, { items, ...answer }: SearchAnswer) {
    super({ filter, events: null })
    this.answer = answer
    this.groups = new Map(items.map((i) => [i.asset.id, groupOf(i)]))
    // The groups must each be one run. The server lists text before what looks like the description.
    this.items = GROUPS.flatMap((group) => items.filter((i) => groupOf(i) === group))
    this.index = new RankedIndex(this.items, this.groups)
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
    this.index = new RankedIndex(this.items.filter((i) => !this.gone.has(i.asset.id)), this.groups)
    this.emit({ type: 'reset', index: this.index })
  }

  /** Changes of the library do not reorder what was found; only a removal that failed is undone. */
  override schedule(kind: 'sync' | 'refetch') {
    if (kind === 'refetch') this.bringBack()
  }
}

/** Nothing yet: what a page shows while it has no list to show in the meantime. */
export const NO_RESULTS = new ResultsLoader({}, { items: [], indexed: 0, total: 0, ready: true })
