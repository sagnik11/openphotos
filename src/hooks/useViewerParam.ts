import { useLocation, useNavigate, useSearchParams } from 'react-router'

/**
 * The open photo lives in `?open=<id>`. Opening pushes one history entry, stepping replaces it,
 * and closing goes back (or replaces when the page was loaded with the viewer already open).
 */
export function useViewerParam() {
  const [, setParams] = useSearchParams()
  const { search, state } = useLocation() as { search: string; state: { viewer?: boolean } | null }
  const navigate = useNavigate()
  const openId = new URLSearchParams(search).get('open')

  const setOpen = (id: string, replace: boolean) =>
    setParams(
      (p) => {
        const next = new URLSearchParams(p)
        next.set('open', id)
        return next
      },
      { replace, state: { viewer: true } },
    )

  return {
    openId,
    open: (id: string) => setOpen(id, false),
    step: (id: string) => setOpen(id, true),
    close() {
      if (state?.viewer) return navigate(-1)
      setParams(
        (p) => {
          const next = new URLSearchParams(p)
          next.delete('open')
          return next
        },
        { replace: true },
      )
    },
  }
}
