/**
 * The page-wide shortcuts: one `keydown` listener, and whoever can carry a command out registers for it. A component
 * that handles its own keys (the grid's arrows, the viewer) runs first and calls `preventDefault`.
 */
import { useEffect, useLayoutEffect, useRef, useSyncExternalStore } from 'react'
import { isTextEntry } from '../selection/selection'
import { COMMAND_IDS, COMMANDS, isCharacterKey, matchCommand, singleKeysOn, subscribeSingleKeys, type Combo, type CommandId } from './shortcuts'

/** A handler returns false when there was nothing to do, so the key keeps its usual meaning. */
export type Handlers = Partial<Record<CommandId, (e: KeyboardEvent) => unknown>>

type Entry = { current: Handlers }
const entries: Entry[] = []
/** How long after G or V the second key counts. */
const PREFIX_MS = 1500
let prefix: { key: 'g' | 'v'; until: number } | null = null

/** Modal dialogs and popups have their own keys; nothing behind them answers. */
const inPopup = (target: EventTarget | null) =>
  !!document.querySelector('dialog[open]') || (target instanceof Element && !!target.closest('dialog, [role="dialog"], [role="menu"], [role="listbox"]'))

function run(id: CommandId, e: KeyboardEvent): boolean {
  // The latest to register first: a page before the app around it.
  for (let i = entries.length - 1; i >= 0; i--) {
    const handler = entries[i]!.current[id]
    if (handler && handler(e) !== false) return true
  }
  return false
}

const registered = (after: Combo['after']) =>
  COMMAND_IDS.filter((id) => COMMANDS[id].combos.some((c) => c.after === after) && entries.some((entry) => entry.current[id]))

function onKeyDown(e: KeyboardEvent) {
  if (e.defaultPrevented || e.isComposing || ['Shift', 'Control', 'Alt', 'Meta'].includes(e.key)) return
  if (inPopup(e.target)) {
    prefix = null
    return
  }
  const typing = isTextEntry(e.target)
  const plain = !e.ctrlKey && !e.metaKey && !e.altKey
  const pending = prefix && Date.now() < prefix.until ? prefix.key : undefined
  prefix = null
  if (pending && !typing && plain && e.key.length === 1) {
    // The second key belongs to the first: "G then A" never adds to an album.
    e.preventDefault()
    const id = matchCommand(e, registered(pending), pending)
    if (id) run(id, e)
    return
  }
  if (!typing && plain && !e.shiftKey && singleKeysOn()) {
    const key = e.key.toLowerCase()
    if ((key === 'g' || key === 'v') && registered(key).length) {
      e.preventDefault()
      prefix = { key, until: Date.now() + PREFIX_MS }
      return
    }
  }
  // Two commands can share a key: each is tried until one does something.
  for (const id of registered(undefined)) {
    if (typing && !COMMANDS[id].inFields) continue
    if (!matchCommand(e, [id])) continue
    // "/" is typed in a field, though the command it belongs to works there through Ctrl+K.
    if (typing && COMMANDS[id].combos.some((c) => isCharacterKey(c) && c.key === e.key.toLowerCase()) && plain) continue
    if (run(id, e)) {
      e.preventDefault()
      return
    }
  }
}

/** Registers handlers while `enabled`. */
export function useShortcuts(handlers: Handlers, enabled = true) {
  const latest = useRef(handlers)
  // With the change on screen, not some time after it: a key pressed in between would act on what was there before.
  useLayoutEffect(() => {
    latest.current = handlers
  })
  useEffect(() => {
    if (!enabled) return
    const entry: Entry = latest
    entries.push(entry)
    if (entries.length === 1) document.addEventListener('keydown', onKeyDown)
    return () => {
      entries.splice(entries.indexOf(entry), 1)
      if (!entries.length) document.removeEventListener('keydown', onKeyDown)
    }
  }, [enabled])
}

export const useSingleKeys = () => useSyncExternalStore(subscribeSingleKeys, singleKeysOn)
