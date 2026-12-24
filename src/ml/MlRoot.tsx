import { useEffect } from 'react'
import { refreshMl } from './api'
import { MlNotice } from './MlNotice'
import { mlState } from './state'

/** Without an answer it is asked for again after these, and when the connection is back. */
const RETRY_MS = [15_000, 60_000, 300_000]

/** Asks once what the server can do, and tells the user what it does with their photos (`MlNotice`). */
export function MlRoot() {
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined
    let tries = 0
    let stopped = false
    const ask = () => {
      clearTimeout(timer)
      refreshMl().then(
        () => window.removeEventListener('online', ask),
        () => {
          mlState.failed()
          const wait = RETRY_MS[tries++]
          if (wait && !stopped) timer = setTimeout(ask, wait)
        },
      )
    }
    // The Account page may have asked already.
    const { status } = mlState.get()
    if (status === 'known' || status === 'absent') return
    ask()
    window.addEventListener('online', ask)
    return () => {
      stopped = true
      clearTimeout(timer)
      window.removeEventListener('online', ask)
    }
  }, [])
  return <MlNotice />
}
