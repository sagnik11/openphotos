import { useSyncExternalStore } from 'react'
import { useTranslation } from 'react-i18next'
import './OfflineNotice.css'

function subscribe(listener: () => void) {
  window.addEventListener('online', listener)
  window.addEventListener('offline', listener)
  return () => {
    window.removeEventListener('online', listener)
    window.removeEventListener('offline', listener)
  }
}

/** Says that the device has no connection, for as long as it has none. The live region is there before it says anything; not a `status`, of which the pages have their own. */
export function OfflineNotice() {
  const { t } = useTranslation()
  const offline = useSyncExternalStore(subscribe, () => navigator.onLine === false)
  return (
    <p aria-live="polite" className={offline ? 'offline-notice' : 'sr-only'}>
      {offline ? t('offline.notice') : ''}
    </p>
  )
}
