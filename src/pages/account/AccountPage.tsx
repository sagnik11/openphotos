import { lazy, Suspense, useCallback, useEffect, useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { Link } from 'react-router'
import { authClient, callAuth } from '../../auth/client'
import { errorText, fieldProblems, needsReauth } from '../../auth/errors'
import { useAuth, useUser } from '../../auth/session'
import { useAction } from '../../auth/useAction'
import { useForm } from '../../auth/useForm'
import { Button } from '../../ui/Button'
import { ErrorSummary, TextField, type FormProblem } from '../../ui/Form'
import { Loading, LoadFailed } from '../../ui/Loading'
import { AboutSection } from './AboutSection'
import { AppearanceSection } from './AppearanceSection'
import { InstallSection } from './InstallSection'
import { KeyboardSection } from './KeyboardSection'
import { LocalLibrarySection } from './LocalLibrarySection'
import { StorageSection } from './StorageSection'
import { PasskeysSection } from './PasskeysSection'
import { describeAgent, formatDate } from './format'
import { Panel, ReauthPrompt } from './shared'

const MlSection = lazy(() => import('../../ml/MlSection').then((m) => ({ default: m.MlSection })))
const AgentsSection = lazy(() => import('../../agents/AgentsSection').then((m) => ({ default: m.AgentsSection })))

function ProfileSection() {
  const { t } = useTranslation()
  const user = useUser()
  const { refresh } = useAuth()
  const form = useForm()
  const [name, setName] = useState(user.displayName)
  const [saved, setSaved] = useState(false)
  const onSubmit = (event: FormEvent) => {
    event.preventDefault()
    setSaved(false)
    void form.submit(
      () => (name.trim() ? [] : [{ fieldId: 'account-name', message: t('field.nameRequired') }]),
      async () => {
        await callAuth<unknown>((fetchOptions) => authClient.updateUser({ name: name.trim(), fetchOptions }) as never)
        await refresh()
        setSaved(true)
      },
    )
  }
  return (
    <Panel id="account-profile" title={t('account.profile.title')}>
      <form onSubmit={onSubmit} noValidate>
        <ErrorSummary problems={form.problems} attempt={form.attempt} />
        <TextField id="account-name" name="name" label={t('field.name')} autoComplete="name" value={name} onChange={(e) => setName(e.target.value)} error={form.fieldErrors['account-name']} />
        <p className="field-hint">{t('account.profile.email', { email: user.email, role: t(`role.${user.role}`) })}</p>
        <Button type="submit" variant="primary" busy={form.pending} busyText={t('busy.saving')}>
          {t('action.save')}
        </Button>
        <p role="status" className="panel-status">
          {saved ? t('account.profile.saved') : ''}
        </p>
      </form>
    </Panel>
  )
}

function PasswordSection() {
  const { t } = useTranslation()
  const user = useUser()
  const form = useForm()
  const [current, setCurrent] = useState('')
  const [next, setNext] = useState('')
  const [confirm, setConfirm] = useState('')
  const [done, setDone] = useState(false)

  const onSubmit = (event: FormEvent) => {
    event.preventDefault()
    setDone(false)
    void form.submit(
      () => {
        const problems: FormProblem[] = []
        if (!current) problems.push({ fieldId: 'account-current', message: t('account.password.currentRequired') })
        if (!next) problems.push({ fieldId: 'account-new', message: t('field.passwordRequired') })
        else if (next !== confirm) problems.push({ fieldId: 'account-confirm', message: t('field.passwordMismatch') })
        return problems
      },
      async () => {
        await callAuth<unknown>(
          (fetchOptions) => authClient.changePassword({ currentPassword: current, newPassword: next, revokeOtherSessions: true, fetchOptions }) as never,
        )
        setCurrent('')
        setNext('')
        setConfirm('')
        setDone(true)
      },
      (error) => fieldProblems(t, error, { password: 'account-new', current: 'account-current' }),
    )
  }

  return (
    <Panel id="account-password" title={t('account.password.title')}>
      <form onSubmit={onSubmit} noValidate>
        <ErrorSummary problems={form.problems} attempt={form.attempt} />
        {/* Lets password managers update the right saved login. */}
        <input type="text" name="username" autoComplete="username" value={user.email} readOnly hidden />
        <TextField id="account-current" name="current-password" type="password" label={t('account.password.current')} autoComplete="current-password" value={current} onChange={(e) => setCurrent(e.target.value)} error={form.fieldErrors['account-current']} />
        <TextField id="account-new" name="new-password" type="password" label={t('field.newPassword')} hint={t('field.passwordHint')} autoComplete="new-password" value={next} onChange={(e) => setNext(e.target.value)} error={form.fieldErrors['account-new']} />
        <TextField id="account-confirm" name="confirm-password" type="password" label={t('field.confirmPassword')} autoComplete="new-password" value={confirm} onChange={(e) => setConfirm(e.target.value)} error={form.fieldErrors['account-confirm']} />
        <p className="field-hint">{t('account.password.note')}</p>
        <Button type="submit" variant="primary" busy={form.pending} busyText={t('busy.saving')}>
          {t('account.password.submit')}
        </Button>
        <p role="status" className="panel-status">
          {done ? t('account.password.done') : ''}
        </p>
      </form>
    </Panel>
  )
}

type SessionRow = { id: string; token: string; userAgent?: string | null; ipAddress?: string | null; createdAt: string | Date }

function SessionsSection({ apps }: { apps: boolean }) {
  const { t } = useTranslation()
  const [rows, setRows] = useState<SessionRow[] | null>(null)
  const [currentId, setCurrentId] = useState<string | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [reauth, setReauth] = useState(false)
  const [status, setStatus] = useState('')
  const act = useAction()

  const load = useCallback(async () => {
    try {
      const [sessions, current] = await Promise.all([
        callAuth<SessionRow[]>((fetchOptions) => authClient.listSessions({ fetchOptions }) as never),
        callAuth<{ session: { id: string } } | null>((fetchOptions) => authClient.getSession({ fetchOptions }) as never),
      ])
      setRows(sessions)
      setCurrentId(current?.session.id ?? null)
      setLoadError(null)
      setReauth(false)
    } catch (error) {
      // Listing sessions needs a fresh session (auth/README.md): ask to sign in again.
      if (needsReauth(error)) setReauth(true)
      else setLoadError(errorText(t, error))
    }
  }, [t])

  useEffect(() => {
    void load()
  }, [load])

  const revoke = async (row: SessionRow) => {
    if (await act.run(async () => void (await callAuth<unknown>((fetchOptions) => authClient.revokeSession({ token: row.token, fetchOptions }) as never)), row.id)) {
      setStatus(t('account.sessions.revoked'))
      await load()
    }
  }
  const revokeOthers = async () => {
    if (await act.run(async () => void (await callAuth<unknown>((fetchOptions) => authClient.revokeOtherSessions({ fetchOptions }) as never)), 'others')) {
      setStatus(t('account.sessions.revokedOthers'))
      await load()
    }
  }

  return (
    <Panel id="account-sessions" title={t('account.sessions.title')}>
      {reauth || act.reauth ? <ReauthPrompt /> : null}
      {loadError && (
        <LoadFailed
          inline
          message={t('account.sessions.loadFailed', { reason: loadError })}
          onRetry={() => {
            setLoadError(null)
            void load()
          }}
        />
      )}
      {!rows && !loadError && !reauth && <Loading shape="rows" count={2} label={t('account.sessions.loading')} />}
      {act.error && <p className="field-error" role="alert">{act.error}</p>}
      {rows && (
        <ul className="row-list">
          {rows.map((row) => {
            const isCurrent = row.id === currentId
            return (
              <li key={row.id}>
                <div className="row-main">
                  <strong>{describeAgent(row.userAgent, t('account.sessions.unknownDevice'))}</strong>
                  <span className="row-sub">
                    {t('account.sessions.started', { date: formatDate(row.createdAt) })}
                    {row.ipAddress ? ` · ${row.ipAddress}` : ''}
                  </span>
                </div>
                {isCurrent ? (
                  <span className="badge">{t('account.sessions.current')}</span>
                ) : (
                  <Button aria-label={t('account.sessions.revokeNamed', { name: describeAgent(row.userAgent, t('account.sessions.unknownDevice')) })} onClick={() => void revoke(row)} {...act.button(row.id)} busyText={t('account.sessions.revoking')}>
                    {t('account.sessions.revoke')}
                  </Button>
                )}
              </li>
            )
          })}
        </ul>
      )}
      {rows && rows.length > 1 && (
        <Button onClick={() => void revokeOthers()} {...act.button('others')} busyText={t('account.sessions.revoking')}>
          {t('account.sessions.revokeOthers')}
        </Button>
      )}
      {apps && (
        <p className="field-hint">
          {t('account.sessions.appsStay')} <a href="#account-agents">{t('account.sessions.toApps')}</a>
        </p>
      )}
      <p role="status" className="sr-only">
        {status}
      </p>
    </Panel>
  )
}

export function AccountPage({ uploading = false }: { uploading?: boolean }) {
  const { t } = useTranslation()
  const user = useUser()
  const { signOut } = useAuth()
  const [leaving, setLeaving] = useState(false)
  const [apps, setApps] = useState(false)
  const admin = user.role === 'owner' || user.role === 'admin'
  return (
    <section className="content settings-page">
      <div className="section-heading">
        <div>
          <p className="eyebrow">{t('account.eyebrow')}</p>
          <h1>{t('account.title')}</h1>
        </div>
        <Button
          busy={leaving}
          busyText={t('account.signingOut')}
          onClick={() => {
            setLeaving(true)
            void signOut().finally(() => setLeaving(false))
          }}
        >
          {t('account.signOut')}
        </Button>
      </div>
      <ProfileSection />
      <PasswordSection />
      <PasskeysSection />
      <SessionsSection apps={apps} />
      <StorageSection />
      <Suspense fallback={null}>
        <AgentsSection key={user.id} onShown={setApps} />
        <MlSection uploading={uploading} />
      </Suspense>
      <AppearanceSection />
      <InstallSection />
      <KeyboardSection />
      <LocalLibrarySection />
      <Panel id="account-export" title={t('export.title')}>
        <p className="panel-lead">{t('export.accountBody')}</p>
        <Link className="btn btn--secondary" to="/export">
          {t('export.accountAction')}
        </Link>
      </Panel>
      <Panel id="account-import" title={t('import.title')}>
        <p className="panel-lead">{t('import.accountBody')}</p>
        <Link className="btn btn--secondary" to="/import">
          {t('import.accountAction')}
        </Link>
      </Panel>
      {admin && (
        <Panel id="account-admin" title={t('account.admin.title')}>
          <ul className="link-list">
            <li>
              <Link to="/admin/users">{t('admin.users.title')}</Link>
            </li>
            {user.role === 'owner' && (
              <>
                <li>
                  <Link to="/admin/storage">{t('admin.storage.title')}</Link>
                </li>
                <li>
                  <Link to="/admin/keys">{t('admin.keys.title')}</Link>
                </li>
              </>
            )}
          </ul>
        </Panel>
      )}
      <AboutSection />
    </section>
  )
}
