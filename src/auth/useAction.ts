import { useCallback, useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { errorText, needsReauth } from './errors'

/**
 * For buttons that act on their own (revoke, rename, enable): runs the action, tracks pending, and keeps the
 * error text and whether the server asked for a fresher session. Returns whether the action succeeded.
 */
export function useAction() {
  const { t } = useTranslation()
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [reauth, setReauth] = useState(false)
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])

  const run = useCallback(
    async (action: () => Promise<void>): Promise<boolean> => {
      setPending(true)
      setError(null)
      setReauth(false)
      try {
        await action()
        return true
      } catch (caught) {
        if (mounted.current) {
          if (needsReauth(caught)) setReauth(true)
          else setError(errorText(t, caught))
        }
        return false
      } finally {
        if (mounted.current) setPending(false)
      }
    },
    [t],
  )

  return { pending, error, reauth, run, clear: () => (setError(null), setReauth(false)) }
}
