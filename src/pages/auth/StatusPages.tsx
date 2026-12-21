import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useAuth } from '../../auth/session'
import { Button } from '../../ui/Button'
import { AuthLayout } from './AuthLayout'

/** Shown while the first answer from the server is outstanding and this browser has used a server before. */
export function Splash() {
  const { t } = useTranslation()
  return (
    <div className="auth-shell">
      <main id="top" className="auth-card" aria-busy="true">
        <p role="status">{t('status.loading')}</p>
      </main>
    </div>
  )
}

/** "Cannot reach your server", with retry. */
export function Unreachable() {
  const { t } = useTranslation()
  const { refresh } = useAuth()
  const [busy, setBusy] = useState(false)
  return (
    <AuthLayout title={t('status.unreachable.title')} lead={t('status.unreachable.body')}>
      <Button
        variant="primary"
        disabled={busy}
        onClick={async () => {
          setBusy(true)
          try {
            await refresh()
          } finally {
            setBusy(false)
          }
        }}
      >
        {t('status.retry')}
      </Button>
    </AuthLayout>
  )
}

/** The server runs but refuses to start (master key problem). `message` is the server's explanation. */
export function KeyError({ message }: { message?: string }) {
  const { t } = useTranslation()
  const { refresh } = useAuth()
  return (
    <AuthLayout title={t('status.keyError.title')} lead={t('status.keyError.body')}>
      {message && <p className="auth-detail">{message}</p>}
      <Button variant="primary" onClick={() => void refresh()}>
        {t('status.retry')}
      </Button>
    </AuthLayout>
  )
}

/** For members while the owner has not confirmed the recovery kit yet. */
export function OwnerFinishing() {
  const { t } = useTranslation()
  const { refresh, signOut } = useAuth()
  return (
    <AuthLayout title={t('status.ownerFinishing.title')} lead={t('status.ownerFinishing.body')}>
      <div className="auth-actions">
        <Button variant="primary" onClick={() => void refresh()}>
          {t('status.checkAgain')}
        </Button>
        <Button onClick={() => void signOut()}>{t('account.signOut')}</Button>
      </div>
    </AuthLayout>
  )
}
