import { useCallback, useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { errorText, needsReauth } from './errors'

/**
 * For buttons that act on their own (revoke, rename, enable): runs the action, tracks pending, and keeps the
 * error text and whether the server asked for a fresher session. Returns whether the action succeeded. Where several
 * buttons share one, `run(action, key)` names the one that acts and `button(key)` is what each passes to its Button:
 * the one that acts is busy, the others are disabled.
 */
export function useAction() {
  const { t } = useTranslation()
  const [pending, setPending] = useState(false)
  const [key, setKey] = useState<string | null>(null)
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
    async (action: () => Promise<void>, name: string | null = null): Promise<boolean> => {
      setPending(true)
      setKey(name)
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

  const button = (name: string) => (pending ? (key === name ? { busy: true } : { disabled: true }) : {})

  return { pending, error, reauth, run, button, clear: () => (setError(null), setReauth(false)) }
}
