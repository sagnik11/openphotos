/**
 * Where focus goes when what had it is gone (a dialog's opener that the dialog's own action removed): never left on the
 * page. The timeline answers with the photo now in that place; elsewhere it is a grid's tab stop, or the main area.
 * Focus that is on something already stays there, and the page does not scroll.
 */
const EVENT = 'openphotos:return-focus'

export function returnFocus() {
  if (document.activeElement && document.activeElement !== document.body) return
  if (!document.dispatchEvent(new Event(EVENT, { cancelable: true }))) return
  const target = document.querySelector<HTMLElement>('[role="grid"] [tabindex="0"]') ?? document.querySelector<HTMLElement>('main')
  if (!target) return
  if (!target.hasAttribute('tabindex')) target.tabIndex = -1
  target.focus({ preventScroll: true })
}

/** `take` focuses something and says so; what it returns removes the listener. */
export function onReturnFocus(take: () => boolean): () => void {
  const listener = (e: Event) => {
    if (!e.defaultPrevented && take()) e.preventDefault()
  }
  document.addEventListener(EVENT, listener)
  return () => document.removeEventListener(EVENT, listener)
}
