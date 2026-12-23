import { useSyncExternalStore } from 'react'

/** The person's choice of theme. public/theme.js keeps it and applies it, from before the first paint. */
export type ThemeChoice = 'system' | 'light' | 'dark'
export type Theme = 'light' | 'dark'

declare global {
  interface Window {
    openPhotosTheme?: { choice: () => ThemeChoice; choose: (next: ThemeChoice) => void }
  }
}

function subscribe(listener: () => void) {
  window.addEventListener('openphotos:theme', listener)
  return () => window.removeEventListener('openphotos:theme', listener)
}

export const chooseTheme = (next: ThemeChoice) => window.openPhotosTheme?.choose(next)

export const useThemeChoice = () => useSyncExternalStore(subscribe, () => window.openPhotosTheme?.choice() ?? 'system')

/** The theme on screen now, for what CSS does not style (the map's style). */
export const useTheme = () =>
  useSyncExternalStore(subscribe, (): Theme => (document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light'))
