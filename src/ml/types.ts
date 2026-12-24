/** The answers of the routes for smart search and people (docs/design/search-and-people.md, section 7). */
import type { AssetRow } from '../store/api'

export type MlWork = 'off' | 'waiting' | 'preparing' | 'indexing' | 'idle' | 'paused' | 'needs_ok' | 'failed'

export type MlFeature = {
  /** False: the operator switched it off for the whole server, or the server has not got it. */
  available: boolean
  /** The owner's switch; null for everybody else. */
  on: boolean | null
  state: MlWork
  /** The caller's own library. */
  done: number
  total: number
  failed: number
  /** The owner only, and only where the server knows its price. */
  costSoFarUsd: number | null
  costEstimateUsd: number | null
  secondsLeft: number | null
}

export type MlAnswer = {
  search: MlFeature
  /** `onForMe`: the user's switch for their own library. */
  people: MlFeature & { onForMe: boolean }
  notice: { version: number; answered: boolean }
}

export type MlDeleted = { faces: number; people: number; pictures: number; vectors: number }

export type SearchItem = { asset: AssetRow; match: 'name' | 'strong' | 'weak' }

export type SearchAnswer = {
  items: SearchItem[]
  /** How many of the photos can be found by description so far. */
  indexed: number
  total: number
  /** False: the server cannot compare yet, so these are matches of the name only. */
  ready: boolean
}
