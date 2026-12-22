import { useCallback, useEffect, useState } from 'react'

/** A toast's optional button (Undo). */
export type ToastAction = { label: string; onAction: () => void }
export type ToastMessage = { message: string; action?: ToastAction }
/** What callers pass: plain text, or text with an action. */
export type ToastInput = string | ToastMessage

/** How long a toast stays: 2.6 seconds, or 8 with a button or a long text, so there is time to reach or read it. */
export const TOAST_MS = 2600
export const TOAST_ACTION_MS = 8000
const LONG_TEXT = 100

/** A message that clears itself after a while; a new message replaces the old one and restarts the clock. */
export function useToast() {
  const [toast, setState] = useState<(ToastMessage & { id: number }) | null>(null)
  useEffect(() => {
    if (!toast) return
    const t = setTimeout(() => setState(null), toast.action || toast.message.length > LONG_TEXT ? TOAST_ACTION_MS : TOAST_MS)
    return () => clearTimeout(t)
  }, [toast])
  const setToast = useCallback((input: ToastInput) => {
    if (!input) return setState(null)
    const message = typeof input === 'string' ? { message: input } : input
    setState((previous) => ({ ...message, id: (previous?.id ?? 0) + 1 }))
  }, [])
  const dismiss = useCallback(() => setState(null), [])
  return [toast, setToast, dismiss] as const
}
