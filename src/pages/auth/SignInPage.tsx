import { useEffect, useRef, useState, useSyncExternalStore, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { Link } from 'react-router'
import { isApiError } from '../../api/http'
import { authClient, callAuth } from '../../auth/client'
import { errorText } from '../../auth/errors'
import { useAuth } from '../../auth/session'
import { useForm } from '../../auth/useForm'
import { Button } from '../../ui/Button'
import { subscribeKept, uploadsWait } from '../../upload/keep'
import { ErrorSummary, TextField } from '../../ui/Form'
import { AuthLayout } from './AuthLayout'

const webAuthnSupported = () => typeof window !== 'undefined' && typeof window.PublicKeyCredential === 'function'

/** Passkey ceremonies the user dismissed or that found nothing: not worth an error on the conditional path. */
const quietPasskeyCodes = new Set(['auth_cancelled', 'error_ceremony_aborted', 'error_cancelled'])

export function SignInPage() {
  const { t } = useTranslation()
  const { state, refresh } = useAuth()
  const form = useForm()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [passkeyBusy, setPasskeyBusy] = useState(false)
  const mounted = useRef(true)

  const uploads = useSyncExternalStore(subscribeKept, uploadsWait)
  const notice = state.status === 'signed-out' ? state.notice : undefined

  const finish = async () => {
    await refresh()
  }

  // Conditional UI: a browser that supports it offers saved passkeys in the email field's autofill list.
  useEffect(() => {
    mounted.current = true
    let cancelled = false
    const available = window.PublicKeyCredential?.isConditionalMediationAvailable?.()
    void Promise.resolve(available).then(async (ok) => {
      if (!ok || cancelled) return
      try {
        await callAuth<unknown>((fetchOptions) => authClient.signIn.passkey({ autoFill: true }, fetchOptions) as never, { sessionCall: false })
        if (!cancelled) await finish()
      } catch (error) {
        // A dismissed or unavailable conditional request is routine; a real refusal (disabled account) is shown.
        if (!cancelled && isApiError(error) && !quietPasskeyCodes.has(error.code ?? '') && error.status !== 400) {
          form.fail([{ message: errorText(t, error) }])
        }
      }
    })
    return () => {
      cancelled = true
      mounted.current = false
    }
    // Starts once per visit to the screen.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const onSubmit = (event: FormEvent) => {
    event.preventDefault()
    void form.submit(
      () => {
        const problems = []
        if (!email.trim()) problems.push({ fieldId: 'signin-email', message: t('signIn.emailRequired') })
        if (!password) problems.push({ fieldId: 'signin-password', message: t('signIn.passwordRequired') })
        return problems
      },
      async () => {
        await callAuth<unknown>((fetchOptions) => authClient.signIn.email({ email: email.trim(), password, fetchOptions }), { sessionCall: false })
        await finish()
      },
    )
  }

  const signInWithPasskey = async () => {
    setPasskeyBusy(true)
    try {
      await callAuth<unknown>((fetchOptions) => authClient.signIn.passkey({}, fetchOptions) as never, { sessionCall: false })
      await finish()
    } catch (error) {
      if (mounted.current) form.fail([{ message: errorText(t, error) }])
    } finally {
      if (mounted.current) setPasskeyBusy(false)
    }
  }

  return (
    <AuthLayout title={t('signIn.title')} lead={t('signIn.lead')}>
      {notice && (
        <p className="auth-notice" role="status">
          {notice === 'reauth' ? t('signIn.noticeReauth') : t('signIn.noticeExpired')}
          {uploads && ` ${t('signIn.noticeUploads')}`}
        </p>
      )}
      <form onSubmit={onSubmit} noValidate>
        <ErrorSummary problems={form.problems} attempt={form.attempt} />
        <TextField
          id="signin-email"
          name="username"
          type="email"
          label={t('field.email')}
          autoComplete="username webauthn"
          inputMode="email"
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          error={form.fieldErrors['signin-email']}
        />
        <TextField
          id="signin-password"
          name="password"
          type="password"
          label={t('field.password')}
          autoComplete="current-password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          error={form.fieldErrors['signin-password']}
        />
        <Button type="submit" variant="primary" size="lg" busy={form.pending} busyText={t('signIn.submitting')} disabled={passkeyBusy}>
          {t('signIn.submit')}
        </Button>
      </form>
      <p className="auth-foot">
        <Link className="auth-link" to="/forgot-password">
          {t('signIn.forgot')}
        </Link>
      </p>
      {webAuthnSupported() && (
        <div className="auth-alt">
          <p>{t('signIn.or')}</p>
          <Button size="lg" onClick={() => void signInWithPasskey()} busy={passkeyBusy} busyText={t('signIn.passkeyWaiting')} disabled={form.pending}>
            {t('signIn.passkey')}
          </Button>
        </div>
      )}
    </AuthLayout>
  )
}
