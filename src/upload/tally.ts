import type { UploadItemView } from './engine'

/** Chosen files that are not in the list: skipped when they were added, or taken off before they were uploaded. */
export type LeftOut = { skipped: number; removed: number }
export const NONE_LEFT_OUT: LeftOut = { skipped: 0, removed: 0 }

/** What became of the files. Each finished or failed file is in exactly one of these numbers. */
export type Tally = {
  uploaded: number
  restored: number
  /** In the library before these files were chosen. */
  already: number
  /** The same bytes as another file that was chosen with them. */
  copies: number
  failed: number
  /** The items counted in `copies`. */
  copyIds: ReadonlySet<string>
  /** Names of the photos uploaded from this list, by asset id: known without asking the server. */
  names: ReadonlyMap<string, string>
}

/** Which of the files with the same bytes stands for the photo: the one that brought it in, if one did. */
const rank = (item: UploadItemView) => (item.state === 'done' ? 3 : item.restored ? 2 : 1)

const cache = new WeakMap<readonly UploadItemView[], Tally>()

/**
 * Counts the list. The server answers "duplicate" both for a photo that was there before and for the second of two equal
 * files chosen together. Those are told apart here: of the files of one batch that ended as the same photo, one
 * stands for it and the others are copies.
 */
export function tallyUploads(items: readonly UploadItemView[]): Tally {
  const known = cache.get(items)
  if (known) return known

  const stands = new Map<string, UploadItemView>()
  const names = new Map<string, string>()
  const keyOf = (item: UploadItemView) => `${item.batch ?? 0}/${item.assetId}`
  const finished = items.filter((i) => i.state === 'done' || i.state === 'duplicate')
  for (const item of finished) {
    const other = stands.get(keyOf(item))
    if (!other || rank(item) > rank(other)) stands.set(keyOf(item), item)
    if (item.state === 'done' && item.assetId && !names.has(item.assetId)) names.set(item.assetId, item.name)
  }

  const copyIds = new Set<string>()
  const tally: Tally = { uploaded: 0, restored: 0, already: 0, copies: 0, failed: 0, copyIds, names }
  for (const item of finished) {
    if (stands.get(keyOf(item)) !== item) {
      copyIds.add(item.id)
      tally.copies++
    } else if (item.state === 'done') tally.uploaded++
    else if (item.restored) tally.restored++
    else tally.already++
  }
  for (const item of items) if (item.state === 'failed') tally.failed++
  cache.set(items, tally)
  return tally
}
