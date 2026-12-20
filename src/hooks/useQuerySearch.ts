import { useSearchParams } from 'react-router'

/** The `?q=` part of the URL on its own, so links keep the search while dropping `open`. */
export function useQuerySearch(): string {
  const [params] = useSearchParams()
  const q = params.get('q')
  return q ? `?${new URLSearchParams({ q })}` : ''
}
