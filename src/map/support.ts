/** What a page needs to know before it loads MapLibre: whether a map can be drawn, and the style's address. */

export function hasWebGL(): boolean {
  try {
    const canvas = document.createElement('canvas')
    return !!(canvas.getContext('webgl2') ?? canvas.getContext('webgl'))
  } catch {
    return false
  }
}

/** The server's style in the UI language (its primary subtag) when the server can take it, else in English. */
export function mapStyleUrl(language: string | undefined, theme: 'light' | 'dark' = 'light'): string {
  const primary = (language ?? 'en').split('-')[0]!.toLowerCase()
  return `/api/maps/style.json?lang=${/^[a-z]{2,3}$/.test(primary) ? primary : 'en'}${theme === 'dark' ? '&theme=dark' : ''}`
}
