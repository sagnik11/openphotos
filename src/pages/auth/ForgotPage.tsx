import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { Link } from 'react-router'
import { askForReset, fetchSetupStatus } from '../../auth/api'
import { errorText } from '../../auth/errors'
import { useForm } from '../../auth/useForm'
import { Button } from '../../ui/Button'
import { ErrorSummary, TextField } from '../../ui/Form'
import { Loading, LoadFailed } from '../../ui/Loading'
import { AuthLayout } from './AuthLayout'
import { MAIL_DOCS } from './mailDocs'

function ToSignIn() {
  const { t } = useTranslation()
  return (
    <p className="auth-foot">
      <Link className="auth-link" to="/sign-in">
        {t('link.toSignIn')}
      </Link>
    </p>
  )
}

/**
 * `/forgot-password`: asks for a reset link by mail. The server answers the same whether or not the address has an
 * account, so this page cannot say more than "if there is one". On a server that sends no mail it says who can help.
 */
export function ForgotPage() {
  const { t } = useTranslation()
  const form = useForm()
  const [mail, setMail] = useState<boolean | null>(null)
  const [failed, setFailed] = useState<string | null>(null)
  const [email, setEmail] = useState('')
  /** The address the link was asked for: the field may have changed while the server answered. */
  const [sentTo, setSentTo] = useState<string | null>(null)

  const load = useCallback(() => {
    setFailed(null)
    fetchSetupStatus().then(
      (status) => setMail(status.mail === true),
      (error: unknown) => setFailed(errorText(t, error)),
    )
  }, [t])
  useEffect(load, [load])

  if (mail === null) {
    return (
      <AuthLayout title={t('forgot.title')}>
        {failed ? <LoadFailed inline message={failed} onRetry={load} /> : <Loading shape="rows" label={t('forgot.checking')} />}
      </AuthLayout>
    )
  }

  if (!mail) {
    return (
      <AuthLayout title={t('forgot.title')} lead={t('forgot.off')}>
        <p>{t('forgot.offOwner')}</p>
        <p className="auth-foot">
          <a className="auth-link" href={MAIL_DOCS} target="_blank" rel="noreferrer">
            {t('forgot.offDocs')}
          </a>
        </p>
        <ToSignIn />
      </AuthLayout>
    )
  }

  if (sentTo !== null) {
    return (
      <AuthLayout key="sent" title={t('forgot.sentTitle')} lead={t('forgot.sent')} focusOnMount>
        <p>{t('forgot.sentHint', { email: sentTo })}</p>
        <Button size="lg" onClick={() => setSentTo(null)}>
          {t('forgot.again')}
        </Button>
        <ToSignIn />
      </AuthLayout>
    )
  }

  const onSubmit = (event: FormEvent) => {
    event.preventDefault()
    void form.submit(
      () => (email.trim() ? [] : [{ fieldId: 'forgot-email', message: t('field.emailRequired') }]),
      async () => {
        const address = email.trim()
        await askForReset(address)
        setSentTo(address)
      },
    )
  }

  return (
    <AuthLayout title={t('forgot.title')} lead={t('forgot.lead')}>
      <form onSubmit={onSubmit} noValidate>
        <ErrorSummary problems={form.problems} attempt={form.attempt} />
        <TextField
          id="forgot-email"
          name="username"
          type="email"
          label={t('field.email')}
          autoComplete="username"
          inputMode="email"
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          error={form.fieldErrors['forgot-email']}
        />
        <Button type="submit" variant="primary" size="lg" busy={form.pending} busyText={t('forgot.submitting')}>
          {t('forgot.submit')}
        </Button>
      </form>
      <ToSignIn />
    </AuthLayout>
  )
}
