/** F6 and Shift+F6 go round the page's regions (04 section 9): top bar, filter bar, selection bar, content. */
const REGIONS = ['.topbar', '.filter-bar', '.selection-bar__actions', '.content']
const FOCUSABLE = 'a[href], button:not(:disabled), input:not(:disabled):not([type="file"]), select, [tabindex]'

/** Rendered and not hidden by CSS. Where there is no layout (jsdom) everything counts. */
const shown = (el: Element) => typeof el.checkVisibility !== 'function' || el.checkVisibility({ visibilityProperty: true })

/** Where focus lands in a region: the grid's tab stop in the content, else the first control. */
function entryOf(region: Element): HTMLElement | null {
  const content = region.matches('.content')
  const tabStop = content ? region.querySelector<HTMLElement>('[role="grid"] [tabindex="0"]') : null
  if (tabStop) return tabStop
  const controls = [...region.querySelectorAll<HTMLElement>(FOCUSABLE)]
  return controls.find((el) => el.tabIndex >= 0 && shown(el) && !(content && el.closest('.filter-bar, .selection-bar'))) ?? null
}

export function cycleRegion(backwards: boolean): boolean {
  const stops = REGIONS.flatMap((selector) => {
    const region = document.querySelector(selector)
    const entry = region && entryOf(region)
    return region && entry ? [{ region, entry }] : []
  })
  if (!stops.length) return false
  const focused = document.activeElement
  // The filter and selection bars are inside the content: the innermost region that holds focus is the current one.
  let at = -1
  stops.forEach((s, i) => {
    if (focused && s.region.contains(focused) && (at < 0 || stops[at]!.region.contains(s.region))) at = i
  })
  const step = backwards ? -1 : 1
  const next = at < 0 ? (backwards ? stops.length - 1 : 0) : (at + step + stops.length) % stops.length
  stops[next]!.entry.focus()
  return true
}
