import { useSyncExternalStore } from 'react'

/** Chrome's and Edge's offer to install; not in the DOM types. */
type InstallPrompt = Event & { prompt: () => Promise<unknown>; userChoice: Promise<unknown> }

/** `button`: the browser offers installing. `ios`, `mac`: Safari's own steps. `menu`: look in the browser's menu. */
export type InstallWay = 'installed' | 'button' | 'ios' | 'mac' | 'menu'

let offer: InstallPrompt | null = null
let installed = false
const listeners = new Set<() => void>()
const changed = () => listeners.forEach((listener) => listener())

/**
 * Keeps the browser's offer for the button in Settings. Called once, before the app renders: the offer comes early and
 * only once. `preventDefault` keeps the browser's own banner away (no pop-ups).
 */
export function watchInstall() {
  window.addEventListener('beforeinstallprompt', (event) => {
    event.preventDefault()
    offer = event as InstallPrompt
    changed()
  })
  window.addEventListener('appinstalled', () => {
    offer = null
    installed = true
    changed()
  })
}

export async function install() {
  const prompt = offer
  if (!prompt) return
  // An offer can be used once, whatever the answer.
  offer = null
  await prompt.prompt()
  await prompt.userChoice
  changed()
}

export function installWay(): InstallWay {
  const standalone =
    window.matchMedia?.('(display-mode: standalone)').matches || (navigator as { standalone?: boolean }).standalone === true
  if (standalone || installed) return 'installed'
  if (offer) return 'button'
  const agent = navigator.userAgent
  // An iPad says it is a Mac, but a Mac has no touch screen.
  if (/iPhone|iPad|iPod/.test(agent) || (/Macintosh/.test(agent) && navigator.maxTouchPoints > 1)) return 'ios'
  if (/Macintosh/.test(agent) && /Safari\//.test(agent) && !/Chrome|Chromium|Edg\/|Firefox/.test(agent)) return 'mac'
  return 'menu'
}

const subscribe = (listener: () => void) => {
  listeners.add(listener)
  return () => void listeners.delete(listener)
}

export const useInstallWay = () => useSyncExternalStore(subscribe, installWay)
