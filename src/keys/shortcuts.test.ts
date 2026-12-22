import { afterEach, describe, expect, it } from 'vitest'
import { COMMAND_IDS, COMMANDS, isCharacterKey, matchCommand, setSingleKeys } from './shortcuts'

const press = (key: string, mods: Partial<Record<'ctrlKey' | 'metaKey' | 'shiftKey' | 'altKey', boolean>> = {}) => ({
  key,
  ctrlKey: false,
  metaKey: false,
  shiftKey: false,
  altKey: false,
  ...mods,
})

afterEach(() => localStorage.clear())

describe('shortcuts', () => {
  it('tells apart the same key with other modifiers', () => {
    expect(matchCommand(press('s'), ['viewerFavorite', 'viewerShare'])).toBe('viewerFavorite')
    expect(matchCommand(press('S', { shiftKey: true }), ['viewerFavorite', 'viewerShare'])).toBe('viewerShare')
    expect(matchCommand(press('ArrowLeft', { ctrlKey: true, shiftKey: true }), ['gridMove', 'extend', 'reorder'])).toBe('reorder')
    // Caps Lock changes the letter, not its meaning.
    expect(matchCommand(press('A'), ['addToAlbum'])).toBe('addToAlbum')
  })

  it('leaves the browser its own keys: Back and Forward, the address bar, the tab keys', () => {
    for (const e of [press('ArrowLeft', { altKey: true }), press('ArrowLeft', { metaKey: true }), press('F6', { ctrlKey: true }), press('s', { ctrlKey: true }), press('d', { altKey: true })]) {
      // (Alt with an arrow resizes a column, on a list column header only.)
      expect(matchCommand(e, COMMAND_IDS.filter((id) => id !== 'listResize')), e.key).toBeNull()
    }
  })

  it('turns off every key that types a character, and no other', () => {
    setSingleKeys(false)
    for (const id of COMMAND_IDS) {
      for (const combo of COMMANDS[id].combos) {
        const e = press(combo.key, { shiftKey: !!combo.shift, altKey: !!combo.alt, ctrlKey: !!combo.mod })
        if (combo.mod === 'platform') continue
        if (isCharacterKey(combo)) expect(matchCommand(e, [id], combo.after), `${id} ${combo.key}`).toBeNull()
        else expect(matchCommand(e, [id], combo.after), `${id} ${combo.key}`).toBe(id)
      }
    }
    expect(matchCommand(press('/'), ['search'])).toBeNull()
    expect(matchCommand(press(' '), ['toggle'])).toBe('toggle')
  })
})
