/**
 * Photos being dragged out of the grid (OP-041): onto an album in the sidebar, or to another place in album order.
 * What is dragged is kept here, from `dragstart` to `dragend`: `getData` is empty until the drop, and not every WebKit
 * passes a custom type on to the drop target, so the type cannot be relied on to recognise the drag.
 */
export const PHOTO_DRAG = 'application/x-openphotos-photos'

export type PhotoDrag = {
  ids: string[]
  /** Those that are not the user's own (they cannot be added to another album). */
  foreign: string[]
}

let current: PhotoDrag | null = null

export function startPhotoDrag(source: EventTarget, transfer: DataTransfer, drag: PhotoDrag) {
  current = drag
  // On the source itself too: a tile scrolled out of the window is no longer under the grid when its drag ends.
  source.addEventListener('dragend', endPhotoDrag, { once: true })
  transfer.setData(PHOTO_DRAG, JSON.stringify(drag.ids))
  transfer.effectAllowed = 'copyMove'
}

export const endPhotoDrag = () => {
  current = null
}

/** What this drag carries, or null when it is not a drag of photos from this page (a file drag never is). */
export const photoDrag = (transfer: DataTransfer | null): PhotoDrag | null =>
  transfer && !Array.from(transfer.types).includes('Files') ? current : null
