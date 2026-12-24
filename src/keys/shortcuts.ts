/**
 * Every keyboard shortcut in one place (OP-040, 04-browse-sort-filter.md section 9). The key handlers match events
 * against this list (`matchCommand`) and the shortcut dialog is drawn from it, so the two cannot drift.
 */

export type Combo = {
  /** `KeyboardEvent.key`; letters in lower case. */
  key: string
  /** Ctrl or ⌘. `platform` means ⌘ on Apple devices and Ctrl elsewhere, not either. */
  mod?: boolean | 'platform'
  shift?: boolean
  alt?: boolean
  /** A key pressed first, and let go: "G then P". */
  after?: 'g' | 'v'
}

export type Scope = 'global' | 'grid' | 'list' | 'viewer' | 'filters' | 'people'

export const SCOPES: readonly Scope[] = ['global', 'grid', 'list', 'viewer', 'filters', 'people']

export type Spec = {
  scope: Scope
  combos: readonly Combo[]
  /** Only with a server library. */
  server?: boolean
  /** Also while a text field has focus. */
  inFields?: boolean
  /** A mouse gesture, listed with the keys ("Shift + click"). */
  pointer?: boolean
}

const key = (k: string, more: Omit<Combo, 'key'> = {}): Combo => ({ key: k, ...more })
const each = (keys: readonly string[], more: Omit<Combo, 'key'> = {}) => keys.map((k) => key(k, more))

const ARROWS = ['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown']
const ENDS = ['Home', 'End']
const PAGES = ['PageUp', 'PageDown']
const ACROSS = ['ArrowLeft', 'ArrowRight']
const DOWN = ['ArrowUp', 'ArrowDown']

const spec = <T extends Record<string, Spec>>(commands: T) => commands as { [K in keyof T]: Spec }

export const COMMANDS = spec({
  search: { scope: 'global', combos: [key('/'), key('k', { mod: 'platform' })], inFields: true },
  openFilters: { scope: 'global', combos: [key('f')], server: true },
  goPhotos: { scope: 'global', combos: [key('p', { after: 'g' })] },
  goAlbums: { scope: 'global', combos: [key('a', { after: 'g' })] },
  goMap: { scope: 'global', combos: [key('m', { after: 'g' })], server: true },
  goPlaces: { scope: 'global', combos: [key('l', { after: 'g' })], server: true },
  jumpDate: { scope: 'global', combos: [key('d', { after: 'g' })], server: true },
  viewTimeline: { scope: 'global', combos: [key('t', { after: 'v' })], server: true },
  viewList: { scope: 'global', combos: [key('l', { after: 'v' })], server: true },
  viewBento: { scope: 'global', combos: [key('b', { after: 'v' })], server: true },
  groupDay: { scope: 'global', combos: [key('1')], server: true },
  groupMonth: { scope: 'global', combos: [key('2')], server: true },
  groupYear: { scope: 'global', combos: [key('3')], server: true },
  upload: { scope: 'global', combos: [key('u')] },
  help: { scope: 'global', combos: [key('?')] },
  undo: { scope: 'global', combos: [key('z', { mod: true })], server: true },
  regions: { scope: 'global', combos: [key('F6'), key('F6', { shift: true })], inFields: true },

  gridMove: { scope: 'grid', combos: each(ARROWS) },
  gridRowEnds: { scope: 'grid', combos: each(ENDS) },
  gridEnds: { scope: 'grid', combos: each(ENDS, { mod: true }) },
  gridPage: { scope: 'grid', combos: each(PAGES) },
  gridGroup: { scope: 'grid', combos: each(DOWN, { alt: true }), server: true },
  open: { scope: 'grid', combos: [key('Enter')] },
  toggle: { scope: 'grid', combos: [key(' '), key('x')] },
  extend: {
    scope: 'grid',
    combos: [...each([...ARROWS, ...ENDS, ...PAGES, ' '], { shift: true }), ...each(ENDS, { mod: true, shift: true })],
  },
  rangeClick: { scope: 'grid', combos: [key('click', { shift: true })], pointer: true },
  selectAll: { scope: 'grid', combos: [key('a', { mod: true })] },
  clearSelection: { scope: 'grid', combos: [key('Escape')] },
  favorite: { scope: 'grid', combos: [key('s')] },
  addToAlbum: { scope: 'grid', combos: [key('a')], server: true },
  trash: { scope: 'grid', combos: [key('Delete'), key('Backspace')] },
  info: { scope: 'grid', combos: [key('i')] },
  setLocation: { scope: 'grid', combos: [key('l')], server: true },
  reorder: { scope: 'grid', combos: each([...ARROWS, ...ENDS], { mod: true, shift: true }), server: true },

  listRow: { scope: 'list', combos: each(DOWN), server: true },
  listCell: { scope: 'list', combos: each([...ACROSS, ...ENDS]), server: true },
  listOpen: { scope: 'list', combos: [key('Enter')], server: true },
  listSort: { scope: 'list', combos: [key('Enter'), key(' ')], server: true },
  listResize: { scope: 'list', combos: each(ACROSS, { alt: true }), server: true },

  viewerStep: { scope: 'viewer', combos: each(ACROSS) },
  viewerEnds: { scope: 'viewer', combos: each(ENDS) },
  viewerClose: { scope: 'viewer', combos: [key('Escape')] },
  viewerFavorite: { scope: 'viewer', combos: [key('s')] },
  viewerAddToAlbum: { scope: 'viewer', combos: [key('a')], server: true },
  viewerTrash: { scope: 'viewer', combos: [key('Delete'), key('Backspace')] },
  viewerInfo: { scope: 'viewer', combos: [key('i')] },
  viewerSetLocation: { scope: 'viewer', combos: [key('l')], server: true },
  viewerShare: { scope: 'viewer', combos: [key('s', { shift: true })] },
  viewerDownload: { scope: 'viewer', combos: [key('d')], server: true },
  zoomIn: { scope: 'viewer', combos: [key('+'), key('=')] },
  zoomOut: { scope: 'viewer', combos: [key('-'), key('_')] },
  zoomFit: { scope: 'viewer', combos: [key('0')] },
  zoomActual: { scope: 'viewer', combos: [key('1')] },
  pan: { scope: 'viewer', combos: each(ARROWS, { shift: true }) },
  fullscreen: { scope: 'viewer', combos: [key('f')] },
  playPause: { scope: 'viewer', combos: [key(' '), key('k')], server: true },
  mute: { scope: 'viewer', combos: [key('m')], server: true },
  seek: { scope: 'viewer', combos: each(ACROSS), server: true },

  filterMove: { scope: 'filters', combos: each([...ACROSS, ...ENDS]), server: true },
  filterOpen: { scope: 'filters', combos: [key('Enter'), key('ArrowDown')], server: true },
  filterToggle: { scope: 'filters', combos: [key(' ')], server: true },
  filterClose: { scope: 'filters', combos: [key('Escape')], server: true },
  personRename: { scope: 'people', combos: [key('F2')], server: true },
  personMerge: { scope: 'people', combos: [key('m')], server: true },
  personYes: { scope: 'people', combos: [key('y')], server: true },
  personNo: { scope: 'people', combos: [key('n')], server: true },
  personSkip: { scope: 'people', combos: [key('ArrowRight')], server: true },

  removeChip: { scope: 'filters', combos: [key('Backspace')], server: true, inFields: true },
})

export type CommandId = keyof typeof COMMANDS
export const COMMAND_IDS = Object.keys(COMMANDS) as CommandId[]

export function isMacPlatform(): boolean {
  const nav = navigator as Navigator & { userAgentData?: { platform?: string } }
  const platform = nav.userAgentData?.platform || nav.platform || nav.userAgent || ''
  return /mac|iphone|ipad|ipod/i.test(platform)
}

/** A key that types a character, alone: what the setting turns off (WCAG 2.1.4). */
export const isCharacterKey = (c: Combo) => c.key.length === 1 && c.key !== ' ' && !c.mod && !c.alt

type KeyLike = Pick<KeyboardEvent, 'key' | 'ctrlKey' | 'metaKey' | 'shiftKey' | 'altKey'>

export function matchesCombo(e: KeyLike, c: Combo): boolean {
  if (c.mod === 'platform') {
    const mac = isMacPlatform()
    if (mac ? !e.metaKey || e.ctrlKey : !e.ctrlKey || e.metaKey) return false
  } else if ((e.ctrlKey || e.metaKey) !== !!c.mod) return false
  if (e.altKey !== !!c.alt) return false
  // Shift is part of how punctuation and digits are typed (it differs between layouts), so it is not looked at there.
  const typed = c.key.length === 1 && c.key !== ' ' && !/[a-z]/.test(c.key)
  if (!typed && e.shiftKey !== !!c.shift) return false
  return e.key.length === 1 ? e.key.toLowerCase() === c.key : e.key === c.key
}

const SETTING = 'openphotos.shortcuts.singleKey'
const listeners = new Set<() => void>()

/** Single-key shortcuts are on unless turned off on this device. */
export function singleKeysOn(): boolean {
  try {
    return localStorage.getItem(SETTING) !== 'off'
  } catch {
    return true
  }
}

export function setSingleKeys(on: boolean) {
  try {
    localStorage.setItem(SETTING, on ? 'on' : 'off')
  } catch {
    // Storage blocked: the choice cannot be kept.
  }
  listeners.forEach((l) => l())
}

export function subscribeSingleKeys(listener: () => void) {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

/** Which of `ids` this key press is, if any. A command that comes after another key is left to the dispatcher. */
export function matchCommand<K extends CommandId>(e: KeyLike, ids: readonly K[], after?: Combo['after']): K | null {
  const single = singleKeysOn()
  return ids.find((id) => COMMANDS[id].combos.some((c) => c.after === after && (single || !isCharacterKey(c)) && matchesCombo(e, c))) ?? null
}
