import { useEffect, useState } from 'react'

/** A message that clears itself after 2.6 seconds. */
export function useToast() {
  const [toast, setToast] = useState('')
  useEffect(() => {
    if (!toast) return
    const t = setTimeout(() => setToast(''), 2600)
    return () => clearTimeout(t)
  }, [toast])
  return [toast, setToast] as const
}
