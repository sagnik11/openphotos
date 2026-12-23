import { useTranslation } from 'react-i18next'
import { forgetServer } from '../../auth/serverSeen'
import { useAuth, type StartStep } from '../../auth/session'
import { Button } from '../../ui/Button'
import { useDelayed } from '../../ui/useDelayed'
import { AuthLayout } from './AuthLayout'
import { KeyRepair } from './KeyRepair'
import { StartSteps } from './StartScreen'

/** Shown while the code of a sign-in or setup screen loads. */
export function Splash() {
  const { t } = useTranslation()
  const visible = useDelayed(true)
  return (
    <div className="auth-shell">
      {visible && (
        <main id="top" className="auth-card" aria-busy="true">
          <p role="status">{t('status.loading')}</p>
        </main>
      )}
    </div>
  )
}

type UnreachableProps = { step?: StartStep; starting?: boolean; gone?: boolean; message?: string }

/** The start did not finish: which step failed, why as far as it is known, and a retry (which shows the steps again). */
export function Unreachable({ step, starting, gone, message }: UnreachableProps) {
  const { t } = useTranslation()
  const { refresh } = useAuth()
  return (
    <AuthLayout
      title={starting ? t('status.notStarted.title') : t('status.unreachable.title')}
      lead={starting ? t('status.notStarted.body') : gone ? t('status.unreachable.gone') : t('status.unreachable.body')}
    >
      {step && <StartSteps current={step} failed />}
      {message && <p className="auth-detail">{message}</p>}
      <div className="auth-actions">
        <Button variant="primary" onClick={() => void refresh({ restart: true })}>
          {t('status.retry')}
        </Button>
        {gone && (
          <Button
            onClick={() => {
              forgetServer()
              void refresh({ restart: true })
            }}
          >
            {t('status.unreachable.useLocal')}
          </Button>
        )}
      </div>
    </AuthLayout>
  )
}

/** The server runs but refuses to start (master key problem). `message` is the server's explanation. */
export function KeyError({ code, message }: { code?: string; message?: string }) {
  const { t } = useTranslation()
  const { refresh } = useAuth()
  return (
    <AuthLayout title={t('status.keyError.title')} lead={t('status.keyError.body')}>
      {message && <p className="auth-detail">{message}</p>}
      <Button variant="primary" onClick={() => void refresh({ restart: true })}>
        {t('status.retry')}
      </Button>
      {code === 'master_key_mismatch' && <KeyRepair />}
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
        <Button variant="primary" onClick={() => void refresh({ restart: true })}>
          {t('status.checkAgain')}
        </Button>
        <Button onClick={() => void signOut()}>{t('account.signOut')}</Button>
      </div>
    </AuthLayout>
  )
}
