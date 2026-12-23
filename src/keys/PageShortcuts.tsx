import { useTranslation } from 'react-i18next'
import { useNavigate } from 'react-router'
import { ShortcutsDialog } from '../components/ShortcutsDialog'
import { useMapSearch, useQuerySearch } from '../hooks/useQuerySearch'
import type { ToastMessage } from '../hooks/useToast'
import { Button } from '../ui/Button'
import { setShortcutsHelp, useShortcutsHelp } from './help'
import { cycleRegion } from './regions'
import { useShortcuts } from './useShortcuts'

type Props = {
  server: boolean
  toast: ToastMessage | null
  dismissToast: () => void
}

/** The first of `selectors` that is on screen (the small-screen layout has other controls). */
function onScreen(...selectors: string[]): HTMLElement | null {
  const all = selectors.flatMap((s) => [...document.querySelectorAll<HTMLElement>(s)])
  return all.find((el) => el.getClientRects().length > 0) ?? all[0] ?? null
}

/** The shortcuts that work on every page of the app (04 section 9, "Global"), and the dialog that lists them. */
export function PageShortcuts({ server, toast, dismissToast }: Props) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const search = useQuerySearch()
  const mapSearch = useMapSearch()
  const help = useShortcutsHelp()

  const go = (pathname: string, query: string) => void navigate({ pathname, search: query })

  useShortcuts({
    search: (e) => {
      // "/" belongs to any input that has focus, also one that takes no text (a file or a date picker).
      if (e.key === '/' && e.target instanceof HTMLInputElement) return false
      const input = document.querySelector<HTMLInputElement>('.topbar .search input')
      input?.focus()
      input?.select()
    },
    goPhotos: () => go('/', search),
    goAlbums: () => go('/albums', search),
    ...(server && { goMap: () => go('/map', mapSearch), goPlaces: () => go('/places', '') }),
    openFilters: () => {
      const target = onScreen('.filter-bar [data-facet-trigger][tabindex="0"]', '.filter-bar__sheet-btn')
      if (!target) return false
      target.focus()
    },
    upload: () => {
      const button = document.querySelector<HTMLElement>('.topbar .upload-menu button, .topbar .upload-btn')
      if (!button) return false
      button.focus()
      button.click()
    },
    help: () => setShortcutsHelp(true),
    undo: () => {
      if (!toast?.action) return false
      dismissToast()
      toast.action.onAction()
    },
    regions: (e) => cycleRegion(e.shiftKey),
  })

  return (
    <>
      <Button className="shortcuts-link" onClick={() => setShortcutsHelp(true)}>
        {t('keys.show')}
      </Button>
      {help && <ShortcutsDialog server={server} onClose={() => setShortcutsHelp(false)} />}
    </>
  )
}
