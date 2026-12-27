import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { isApiError } from '../../api/http'
import { useTranslation } from 'react-i18next'
import { Link, useLocation, useNavigate, useParams } from 'react-router'
import { acceptInvite, hasSharedAlbums, inspectLink, resetPassword, type LinkInfo } from '../../auth/api'
import { errorText, fieldProblems } from '../../auth/errors'
import { useAuth } from '../../auth/session'
import { useForm } from '../../auth/useForm'
import { Button } from '../../ui/Button'
import { CheckField, ErrorSummary, TextField, type FormProblem } from '../../ui/Form'
import { Loading, LoadFailed } from '../../ui/Loading'
import { AuthLayout } from './AuthLayout'

/** The token is `/invite/:token`, or the fragment of the link the server issues (`/invite#token`, never logged). */
function useLinkToken(): string {
  const { token } = useParams()
  const { hash } = useLocation()
  const [fromHash] = useState(() => decodeURIComponent(hash.replace(/^#/, '')))
  return token ?? fromHash
}

type Inspect = { status: 'loading' } | { status: 'ready'; info: LinkInfo } | { status: 'invalid'; message: string } | { status: 'failed'; message: string; retry: () => void }

function useInspect(token: string, purpose: LinkInfo['purpose']): Inspect {
  const { t } = useTranslation()
  const [result, setResult] = useState<Inspect>({ status: 'loading' })
  const [attempt, setAttempt] = useState(0)
  const retry = useCallback(() => {
    setResult({ status: 'loading' })
    setAttempt((n) => n + 1)
  }, [])
  useEffect(() => {
    let live = true
    if (!token) {
      setResult({ status: 'invalid', message: t('error.code.link_invalid') })
      return
    }
    inspectLink(token).then(
      (info) => {
        if (!live) return
        if (info.purpose !== purpose) setResult({ status: 'invalid', message: t('error.code.link_invalid') })
        else setResult({ status: 'ready', info })
      },
      (error: unknown) => {
        if (!live) return
        // No answer says nothing about the link: only the server can call it invalid.
        const unanswered = isApiError(error) && (error.network || error.status >= 500 || error.status === 429)
        setResult(unanswered ? { status: 'failed', message: errorText(t, error), retry } : { status: 'invalid', message: errorText(t, error) })
      },
    )
    return () => {
      live = false
    }
  }, [token, purpose, t, attempt, retry])
  return result
}

/** While the server looks the link up, or when it did not answer. */
function CheckingLink({ title, inspect }: { title: string; inspect: Extract<Inspect, { status: 'loading' | 'failed' }> }) {
  const { t } = useTranslation()
  return (
    <AuthLayout title={title}>
      {inspect.status === 'loading' ? <Loading shape="rows" label={t('link.checking')} /> : <LoadFailed inline message={inspect.message} onRetry={inspect.retry} />}
    </AuthLayout>
  )
}

function InvalidLink({ message }: { message: string }) {
  const { t } = useTranslation()
  return (
    <AuthLayout title={t('link.invalidTitle')} lead={message}>
      <Link className="auth-link" to="/sign-in">
        {t('link.toSignIn')}
      </Link>
    </AuthLayout>
  )
}

/** Takes just the two messages it needs: the full typed `t` signature is too deep for the compiler over the whole catalogue. */
const validatePasswords = (t: (key: 'field.passwordRequired' | 'field.passwordMismatch') => string, password: string, confirm: string, ids: { password: string; confirm: string }) => {
  const problems: FormProblem[] = []
  if (!password) problems.push({ fieldId: ids.password, message: t('field.passwordRequired') })
  else if (password !== confirm) problems.push({ fieldId: ids.confirm, message: t('field.passwordMismatch') })
  return problems
}

/**
 * `/invite/:token` (and `/invite#token`): choose a name and password and join. The page says whose photos the account
 * will see, before it is made. An invite from an album share (SHR-5) says that it is for shared albums, and nothing
 * of the album or of the other photos on the server. Once the account exists, albums already shared with that email are attached to it, so a new account
 * with shared albums lands on Shared with me.
 */
export function InvitePage() {
  const { t } = useTranslation()
  const token = useLinkToken()
  const inspect = useInspect(token, 'invite')
  const { refresh } = useAuth()
  const navigate = useNavigate()
  const form = useForm()
  const [email, setEmail] = useState('')
  const [name, setName] = useState('')
  const [password, setPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  const [ack, setAck] = useState(false)

  if (inspect.status === 'loading' || inspect.status === 'failed') return <CheckingLink title={t('invite.title')} inspect={inspect} />
  if (inspect.status === 'invalid') return <InvalidLink message={inspect.message} />

  const onSubmit = (event: FormEvent) => {
    event.preventDefault()
    void form.submit(
      () => {
        const problems: FormProblem[] = []
        if (!email.trim()) problems.push({ fieldId: 'invite-email', message: t('field.emailRequired') })
        if (!name.trim()) problems.push({ fieldId: 'invite-name', message: t('field.nameRequired') })
        problems.push(...validatePasswords(t, password, confirm, { password: 'invite-password', confirm: 'invite-confirm' }))
        if (!ack) problems.push({ fieldId: 'invite-ack', message: t('invite.ackRequired') })
        return problems
      },
      async () => {
        await acceptInvite({ token, email: email.trim(), name: name.trim(), password, acknowledgeOperatorAccess: ack })
        const state = await refresh()
        const shared = state.status === 'signed-in' && state.keys === 'ready' && (await hasSharedAlbums())
        navigate(shared ? '/shared' : '/', { replace: true })
      },
      (error) => fieldProblems(t, error, { password: 'invite-password', email: 'invite-email' }),
    )
  }

  return (
    <AuthLayout title={t('invite.title')} lead={
        inspect.info.invitedBy
          ? t('invite.leadBy', { name: inspect.info.invitedBy, role: t(`role.${inspect.info.role}`) })
          : t('invite.lead', { role: t(`role.${inspect.info.role}`) })
      }>
      <form onSubmit={onSubmit} noValidate>
        <ErrorSummary problems={form.problems} attempt={form.attempt} />
        {inspect.info.sees === 'everyone' && <p>{inspect.info.locations ? t('invite.seesEveryoneLocated') : t('invite.seesEveryone')}</p>}
        {inspect.info.sees === 'shared' && <p>{t('invite.seesAlbums')}</p>}
        <TextField id="invite-email" name="username" type="email" label={t('field.email')} autoComplete="username" inputMode="email" value={email} onChange={(e) => setEmail(e.target.value)} error={form.fieldErrors['invite-email']} />
        <TextField id="invite-name" name="name" label={t('field.name')} autoComplete="name" value={name} onChange={(e) => setName(e.target.value)} error={form.fieldErrors['invite-name']} />
        <TextField id="invite-password" name="new-password" type="password" label={t('field.newPassword')} hint={t('field.passwordHint')} autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} error={form.fieldErrors['invite-password']} />
        <TextField id="invite-confirm" name="confirm-password" type="password" label={t('field.confirmPassword')} autoComplete="new-password" value={confirm} onChange={(e) => setConfirm(e.target.value)} error={form.fieldErrors['invite-confirm']} />
        <CheckField id="invite-ack" label={t('invite.ack')} checked={ack} onChange={(e) => setAck(e.target.checked)} error={form.fieldErrors['invite-ack']} />
        <Button type="submit" variant="primary" size="lg" busy={form.pending} busyText={t('setup.account.submitting')}>
          {t('invite.submit')}
        </Button>
      </form>
    </AuthLayout>
  )
}

/** `/reset/:token` (and `/reset#token`): set a new password with a link from the owner or from a mail. */
export function ResetPage() {
  const { t } = useTranslation()
  const token = useLinkToken()
  const inspect = useInspect(token, 'reset')
  const { refresh } = useAuth()
  const navigate = useNavigate()
  const form = useForm()
  const [password, setPassword] = useState('')
  const [confirm, setConfirm] = useState('')

  if (inspect.status === 'loading' || inspect.status === 'failed') return <CheckingLink title={t('reset.title')} inspect={inspect} />
  if (inspect.status === 'invalid') return <InvalidLink message={inspect.message} />

  const onSubmit = (event: FormEvent) => {
    event.preventDefault()
    void form.submit(
      () => validatePasswords(t, password, confirm, { password: 'reset-password', confirm: 'reset-confirm' }),
      async () => {
        await resetPassword({ token, newPassword: password })
        await refresh()
        navigate('/', { replace: true })
      },
      (error) => fieldProblems(t, error, { password: 'reset-password' }),
    )
  }

  const who = inspect.info.email
  return (
    <AuthLayout title={t('reset.title')} lead={who ? t('reset.lead', { email: who }) : t('reset.leadAnon')}>
      <form onSubmit={onSubmit} noValidate>
        <ErrorSummary problems={form.problems} attempt={form.attempt} />
        {/* A hidden username lets password managers save the new password against the right account. */}
        {who && <input type="text" name="username" autoComplete="username" value={who} readOnly hidden />}
        <TextField id="reset-password" name="new-password" type="password" label={t('field.newPassword')} hint={t('field.passwordHint')} autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} error={form.fieldErrors['reset-password']} />
        <TextField id="reset-confirm" name="confirm-password" type="password" label={t('field.confirmPassword')} autoComplete="new-password" value={confirm} onChange={(e) => setConfirm(e.target.value)} error={form.fieldErrors['reset-confirm']} />
        <Button type="submit" variant="primary" size="lg" busy={form.pending} busyText={t('busy.saving')}>
          {t('reset.submit')}
        </Button>
      </form>
    </AuthLayout>
  )
}
