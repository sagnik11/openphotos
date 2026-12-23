// The theme: "Same as this device", "Light" or "Dark", kept in this browser. A plain script in the <head>, so the page
// is in its theme before anything is painted (the Content-Security-Policy allows no inline script). The offline page
// uses it too. src/theme.ts is how the app talks to it.
;(() => {
  const KEY = 'openphotos:theme'
  // The page's colour (--color-paper) in each theme, for the browser's own bars.
  const BAR = { light: '#f9f8f2', dark: '#0f141d' }
  const root = document.documentElement
  const device = matchMedia('(prefers-color-scheme: dark)')

  const known = (value) => (value === 'light' || value === 'dark' ? value : 'system')
  const stored = () => {
    try {
      return known(localStorage.getItem(KEY))
    } catch {
      // Storage is blocked: the choice lasts as long as the page.
      return 'system'
    }
  }
  let choice = stored()

  function apply() {
    const theme = choice === 'system' ? (device.matches ? 'dark' : 'light') : choice
    root.dataset.theme = theme
    // The canvas behind the page, before the stylesheet is there.
    root.style.colorScheme = theme === 'dark' ? 'dark' : ''
    document.querySelector('meta[name="theme-color"]')?.setAttribute('content', BAR[theme])
    dispatchEvent(new Event('openphotos:theme'))
  }

  window.openPhotosTheme = {
    choice: () => choice,
    choose(next) {
      choice = known(next)
      try {
        if (choice === 'system') localStorage.removeItem(KEY)
        else localStorage.setItem(KEY, choice)
      } catch {
        // See stored().
      }
      apply()
    },
  }

  device.addEventListener('change', apply)
  // Another tab changed the choice (a null key: it cleared the storage).
  addEventListener('storage', (event) => {
    if (event.key !== KEY && event.key !== null) return
    choice = stored()
    apply()
  })
  apply()
})()
