/**
 * First-run setup for the owner (`/setup/*`): setup token, owner account, recovery kit (shown once, then two
 * random groups are typed back), connect the bucket, done. The step is part of the URL, so Back works and a
 * reload resumes where the server says setup stands (`stepFor`). The kit exists only in this component's memory.
 *
 * External key mode (the server reports `keySource: 'environment'`, e.g. on Cloudflare): the key was made before
 * deploy with `openphotos keys init` and is a secret the server cannot write. The kit step then registers that key
 * instead of creating one, shows nothing secret, and the owner types two groups of the kit they saved.
 */
import { createContext, useContext, useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { Link, Navigate, Route, Routes, useNavigate } from 'react-router'
import { isApiError } from '../../api/http'
import {
  confirmKit,
  fetchKitChallenge,
  fetchStorage,
  setupKeys,
  setupOwner,
  type KeyChallenge,
  type ShownKit,
  type StorageConfig,
} from '../../auth/api'
import { errorText, fieldProblems } from '../../auth/errors'
import { useAuth } from '../../auth/session'
import { useForm } from '../../auth/useForm'
import { Button } from '../../ui/Button'
import { CheckField, ErrorSummary, TextField, type FormProblem } from '../../ui/Form'
import { Loading, LoadFailed } from '../../ui/Loading'
import { kitParts, stepFor, type Step } from './setupSteps'
import { StorageForm } from '../storage/StorageForm'
import { AuthLayout } from './AuthLayout'
import { Splash } from './StatusPages'

const STEP_ORDER: Exclude<Step, 'confirm'>[] = ['token', 'account', 'kit', 'storage', 'done']

type Wizard = {
  token: string
  setToken: (token: string) => void
  tokenRejected: boolean
  setTokenRejected: (value: boolean) => void
  kit: ShownKit | null
  setKit: (kit: ShownKit | null) => void
}
const WizardContext = createContext<Wizard | null>(null)
const useWizard = () => useContext(WizardContext)!

export function SetupWizard() {
  const { state } = useAuth()
  const [token, setToken] = useState('')
  const [tokenRejected, setTokenRejected] = useState(false)
  const [kit, setKit] = useState<ShownKit | null>(null)
  const value = useMemo(() => ({ token, setToken, tokenRejected, setTokenRejected, kit, setKit }), [token, tokenRejected, kit])
  const plan = stepFor(state, kit !== null, token !== '')
  if (!plan) return <Navigate to="/" replace />
  const gate = (step: Step, element: React.ReactNode) => (plan.allowed.includes(step) ? element : <Navigate to={`/setup/${plan.next}`} replace />)
  return (
    <WizardContext value={value}>
      <Routes>
        <Route index element={<Navigate to={`/setup/${plan.next}`} replace />} />
        <Route path="token" element={gate('token', <TokenStep />)} />
        <Route path="account" element={gate('account', <AccountStep />)} />
        <Route path="kit" element={gate('kit', <KitStep />)} />
        <Route path="confirm" element={gate('confirm', <ConfirmStep />)} />
        <Route path="storage" element={gate('storage', <StorageStep />)} />
        <Route path="done" element={gate('done', <DoneStep />)} />
        <Route path="*" element={<Navigate to={`/setup/${plan.next}`} replace />} />
      </Routes>
    </WizardContext>
  )
}

/** "Step 2 of 5" and the list of steps, for orientation. */
function Progress({ step, tokenRequired = true, skipped }: { step: Step; tokenRequired?: boolean; skipped?: Step }) {
  const { t } = useTranslation()
  const { state } = useAuth()
  const needsToken = state.status === 'setup' ? state.tokenRequired : tokenRequired
  const steps = STEP_ORDER.filter((s) => needsToken || s !== 'token')
  const shown = step === 'confirm' ? 'kit' : step
  const index = steps.indexOf(shown)
  return (
    <nav aria-label={t('setup.progress.label')} className="wizard-progress">
      <p>{t('setup.progress.step', { current: index + 1, total: steps.length })}</p>
      <ol>
        {steps.map((s, i) => (
          <li key={s} aria-current={s === shown ? 'step' : undefined} className={i < index && s !== skipped ? 'is-done' : undefined}>
            {t(`setup.steps.${s}`)}
          </li>
        ))}
      </ol>
    </nav>
  )
}

function TokenStep() {
  const { t } = useTranslation()
  const wizard = useWizard()
  const navigate = useNavigate()
  const form = useForm()
  const [value, setValue] = useState(wizard.token)
  const rejected = wizard.tokenRejected

  const onSubmit = (event: FormEvent) => {
    event.preventDefault()
    void form.submit(
      () => (value.trim() ? [] : [{ fieldId: 'setup-token', message: t('setup.token.required') }]),
      async () => {
        wizard.setToken(value.trim())
        wizard.setTokenRejected(false)
        navigate('/setup/account')
      },
    )
  }

  return (
    <AuthLayout title={t('setup.token.title')} lead={t('setup.token.lead')} focusKey="token" wide>
      <Progress step="token" />
      <form onSubmit={onSubmit} noValidate>
        <ErrorSummary
          problems={rejected && form.problems.length === 0 ? [{ fieldId: 'setup-token', message: t('error.code.invalid_setup_token') }] : form.problems}
          attempt={form.attempt + (rejected ? 1 : 0)}
        />
        <TextField
          id="setup-token"
          name="setup-token"
          label={t('setup.token.label')}
          hint={<>{t('setup.token.hint')} <code>docker compose -f compose.dev.yml logs auth</code></>}
          autoComplete="one-time-code"
          value={value}
          onChange={(e) => setValue(e.target.value)}
          error={form.fieldErrors['setup-token'] ?? (rejected ? t('error.code.invalid_setup_token') : undefined)}
        />
        <Button type="submit" variant="primary" size="lg">
          {t('action.continue')}
        </Button>
      </form>
    </AuthLayout>
  )
}

function AccountStep() {
  const { t } = useTranslation()
  const wizard = useWizard()
  const { refresh, state } = useAuth()
  const navigate = useNavigate()
  const form = useForm()
  const [name, setName] = useState('')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  const tokenRequired = state.status === 'setup' && state.tokenRequired

  const onSubmit = (event: FormEvent) => {
    event.preventDefault()
    void form.submit(
      () => {
        const problems: FormProblem[] = []
        if (!name.trim()) problems.push({ fieldId: 'owner-name', message: t('field.nameRequired') })
        if (!email.trim()) problems.push({ fieldId: 'owner-email', message: t('field.emailRequired') })
        if (!password) problems.push({ fieldId: 'owner-password', message: t('field.passwordRequired') })
        else if (password !== confirm) problems.push({ fieldId: 'owner-confirm', message: t('field.passwordMismatch') })
        return problems
      },
      async () => {
        try {
          await setupOwner({ setupToken: tokenRequired ? wizard.token : undefined, email: email.trim(), name: name.trim(), password })
        } catch (error) {
          if (isApiError(error) && error.code === 'invalid_setup_token') {
            wizard.setToken('')
            wizard.setTokenRejected(true)
            navigate('/setup/token')
            return
          }
          // Someone finished setup first: the server is no longer in setup mode, so the guard sends us to sign in.
          if (isApiError(error) && error.code === 'setup_complete') await refresh()
          throw error
        }
        wizard.setToken('')
        // The session cookie is set; refreshing moves the state on and the wizard shows the kit step.
        await refresh()
      },
      (error) => fieldProblems(t, error, { password: 'owner-password' }),
    )
  }

  return (
    <AuthLayout title={t('setup.account.title')} lead={t('setup.account.lead')} focusKey="account" wide>
      <Progress step="account" />
      <form onSubmit={onSubmit} noValidate>
        <ErrorSummary problems={form.problems} attempt={form.attempt} />
        <TextField id="owner-name" name="name" label={t('field.name')} autoComplete="name" value={name} onChange={(e) => setName(e.target.value)} error={form.fieldErrors['owner-name']} />
        <TextField id="owner-email" name="username" type="email" label={t('field.email')} autoComplete="username" inputMode="email" value={email} onChange={(e) => setEmail(e.target.value)} error={form.fieldErrors['owner-email']} />
        <TextField id="owner-password" name="new-password" type="password" label={t('field.newPassword')} hint={t('field.passwordHint')} autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} error={form.fieldErrors['owner-password']} />
        <TextField id="owner-confirm" name="confirm-password" type="password" label={t('field.confirmPassword')} autoComplete="new-password" value={confirm} onChange={(e) => setConfirm(e.target.value)} error={form.fieldErrors['owner-confirm']} />
        <Button type="submit" variant="primary" size="lg" busy={form.pending} busyText={t('setup.account.submitting')}>
          {t('setup.account.submit')}
        </Button>
      </form>
    </AuthLayout>
  )
}

function kitDocument(kit: ShownKit): string {
  const { prefix, groups } = kitParts(kit.kit)
  return [
    'OpenPhotos recovery kit',
    '',
    `Created: ${new Date().toISOString().slice(0, 10)}`,
    `Key ID: ${kit.masterKeyId}`,
    `Instance: ${kit.instanceId}`,
    '',
    kit.kit,
    '',
    `Prefix: ${prefix}`,
    ...groups.map((g, i) => `Group ${i + 1}: ${g}`),
    '',
    kit.warning,
    '',
  ].join('\n')
}

function KitStep() {
  const { t } = useTranslation()
  const wizard = useWizard()
  const { state, refresh } = useAuth()
  const navigate = useNavigate()
  const form = useForm()
  const [saved, setSaved] = useState(false)
  const [missing, setMissing] = useState(false)
  const { kit } = wizard
  const external = state.status === 'signed-in' && state.keySource === 'environment'

  const download = useMemo(() => (kit ? URL.createObjectURL(new Blob([kitDocument(kit)], { type: 'text/plain' })) : null), [kit])
  useEffect(() => () => void (download && URL.revokeObjectURL(download)), [download])

  if (!kit && external) {
    const keyId = state.status === 'signed-in' ? state.masterKeyId : null
    // Registers the configured key; the answer carries no kit. The refreshed state moves on to the confirm step.
    const register = () =>
      void form.submit(
        () => [],
        async () => {
          await setupKeys()
          await refresh()
          navigate('/setup/confirm')
        },
      )
    return (
      <AuthLayout title={t('setup.external.title')} lead={t('setup.external.lead')} focusKey="kit-external" wide>
        <Progress step="kit" />
        <ErrorSummary problems={form.problems} attempt={form.attempt} />
        <ul className="auth-points">
          <li>{t('setup.external.point1')}</li>
          <li>{t('setup.external.point2')}</li>
          <li>{t('setup.external.point3')}</li>
        </ul>
        {keyId && (
          <p className="kit-meta">
            {t('setup.kit.keyId')}: <code>{keyId}</code>
          </p>
        )}
        <Button variant="primary" size="lg" onClick={register} busy={form.pending} busyText={t('setup.external.continuing')}>
          {t('setup.external.continue')}
        </Button>
      </AuthLayout>
    )
  }

  if (!kit) {
    const create = () =>
      void form.submit(
        () => [],
        async () => {
          const issued = await setupKeys()
          // A server in external key mode answers without a kit: go straight to the confirmation.
          if (issued.kit === null) {
            await refresh()
            navigate('/setup/confirm')
            return
          }
          wizard.setKit({ ...issued, kit: issued.kit })
          await refresh()
        },
      )
    return (
      <AuthLayout title={t('setup.kit.title')} lead={t('setup.kit.lead')} focusKey="kit-intro" wide>
        <Progress step="kit" />
        <ErrorSummary problems={form.problems} attempt={form.attempt} />
        <ul className="auth-points">
          <li>{t('setup.kit.point1')}</li>
          <li>{t('setup.kit.point2')}</li>
          <li>{t('setup.kit.point3')}</li>
        </ul>
        <Button variant="primary" size="lg" onClick={create} busy={form.pending} busyText={t('setup.kit.creating')}>
          {t('setup.kit.create')}
        </Button>
      </AuthLayout>
    )
  }

  const { prefix, groups } = kitParts(kit.kit)
  return (
    <AuthLayout title={t('setup.kit.showTitle')} lead={t('setup.kit.showLead')} focusKey="kit-show" wide>
      <Progress step="kit" />
      <section className="kit-sheet" aria-label={t('setup.kit.sheet')}>
        <h2 className="kit-print-title">{t('setup.kit.printTitle')}</h2>
        <p className="kit-meta">
          {t('setup.kit.keyId')}: <code>{kit.masterKeyId}</code>
        </p>
        <p className="kit-prefix">
          {t('setup.kit.prefix')}: <code>{prefix}</code>
        </p>
        <ol className="kit-groups">
          {groups.map((group, i) => (
            <li key={i}>
              <span className="kit-n">{i + 1}</span>
              <code>{group}</code>
            </li>
          ))}
        </ol>
        <p className="kit-warning">{kit.warning}</p>
      </section>
      <div className="auth-actions">
        {download && (
          <a className="btn btn--secondary" href={download} download="openphotos-recovery-kit.txt">
            {t('setup.kit.download')}
          </a>
        )}
        <Button onClick={() => window.print()}>{t('setup.kit.print')}</Button>
      </div>
      <p className="auth-notice">{t('setup.kit.noReload')}</p>
      <CheckField
        id="kit-saved"
        label={t('setup.kit.saved')}
        checked={saved}
        onChange={(e) => {
          setSaved(e.target.checked)
          setMissing(false)
        }}
        error={missing ? t('setup.kit.savedRequired') : undefined}
      />
      <Button
        variant="primary"
        size="lg"
        onClick={() => (saved ? navigate('/setup/confirm') : setMissing(true))}
      >
        {t('action.continue')}
      </Button>
    </AuthLayout>
  )
}

const normaliseGroup = (value: string) => value.replace(/[\s-]/g, '').toUpperCase()

function ConfirmStep() {
  const { t } = useTranslation()
  const wizard = useWizard()
  const { state, refresh } = useAuth()
  const navigate = useNavigate()
  const form = useForm()
  const [challenge, setChallenge] = useState<KeyChallenge | null>(wizard.kit?.challenge ?? null)
  const [first, setFirst] = useState('')
  const [second, setSecond] = useState('')
  const [loadError, setLoadError] = useState<string | null>(null)
  const requested = useRef(false)

  useEffect(() => {
    if (challenge || loadError || requested.current) return
    requested.current = true
    fetchKitChallenge()
      .then(setChallenge, (error: unknown) => setLoadError(errorText(t, error)))
      .finally(() => {
        requested.current = false
      })
  }, [challenge, loadError, t])

  const keyFile = state.status === 'signed-in' ? state.keyFile : null
  const external = state.status === 'signed-in' && state.keySource === 'environment'
  const [a, b] = challenge?.groups ?? []

  const onSubmit = (event: FormEvent) => {
    event.preventDefault()
    void form.submit(
      () => {
        const problems: FormProblem[] = []
        if (!normaliseGroup(first)) problems.push({ fieldId: 'kit-group-1', message: t('setup.confirm.required', { n: a }) })
        if (!normaliseGroup(second)) problems.push({ fieldId: 'kit-group-2', message: t('setup.confirm.required', { n: b }) })
        return problems
      },
      async () => {
        await confirmKit([normaliseGroup(first), normaliseGroup(second)])
        wizard.setKit(null)
        await refresh()
      },
      (error) => {
        if (isApiError(error) && error.code === 'kit_mismatch') {
          // After repeated misses the server picks new groups; ask again so the labels stay right.
          fetchKitChallenge().then(setChallenge, () => {})
          setFirst('')
          setSecond('')
          return [{ fieldId: 'kit-group-1', message: t('error.code.kit_mismatch') }]
        }
        return null
      },
    )
  }

  return (
    <AuthLayout title={t('setup.confirm.title')} lead={t('setup.confirm.lead')} focusKey="confirm" wide>
      <Progress step="confirm" />
      {!wizard.kit &&
        (external ? (
          <p className="auth-notice">{t('setup.confirm.external')}</p>
        ) : (
          <p className="auth-notice">{t('setup.confirm.noKit', { path: keyFile ?? t('setup.confirm.noKitPath') })}</p>
        ))}
      {loadError && <LoadFailed inline message={loadError} onRetry={() => setLoadError(null)} />}
      {challenge && a !== undefined && b !== undefined ? (
        <form onSubmit={onSubmit} noValidate>
          <ErrorSummary problems={form.problems} attempt={form.attempt} />
          <TextField id="kit-group-1" label={t('setup.confirm.group', { n: a })} autoComplete="off" autoCapitalize="characters" maxLength={12} value={first} onChange={(e) => setFirst(e.target.value)} error={form.fieldErrors['kit-group-1']} />
          <TextField id="kit-group-2" label={t('setup.confirm.group', { n: b })} autoComplete="off" autoCapitalize="characters" maxLength={12} value={second} onChange={(e) => setSecond(e.target.value)} error={form.fieldErrors['kit-group-2']} />
          <div className="auth-actions">
            {wizard.kit && (
              <Button onClick={() => navigate('/setup/kit')}>{t('action.back')}</Button>
            )}
            <Button type="submit" variant="primary" size="lg" busy={form.pending} busyText={t('setup.confirm.submitting')}>
              {t('setup.confirm.submit')}
            </Button>
          </div>
        </form>
      ) : (
        !loadError && <Loading shape="rows" count={2} label={t('setup.confirm.loading')} />
      )}
    </AuthLayout>
  )
}

function StorageStep() {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const [answer, setAnswer] = useState<StorageConfig | 'loading' | 'failed'>('loading')
  useEffect(() => {
    if (answer === 'loading') fetchStorage().then(setAnswer, () => setAnswer('failed'))
  }, [answer])
  const existing = typeof answer === 'string' ? null : answer
  const managed = existing !== null && existing.source === 'environment'
  const connected = existing !== null && existing.configured && existing.source === 'database'
  const [edit, setEdit] = useState(false)
  return (
    <AuthLayout title={t('setup.storage.title')} lead={t('setup.storage.lead')} focusKey="storage" wide>
      <Progress step="storage" />
      {answer === 'loading' ? (
        <Loading shape="rows" label={t('setup.storage.loading')} />
      ) : answer === 'failed' ? (
        <>
          <LoadFailed inline message={t('setup.storage.loadFailed')} onRetry={() => setAnswer('loading')} />
          <div className="auth-skip">
            <Link to="/setup/done">{t('setup.storage.skip')}</Link>
          </div>
        </>
      ) : managed || (connected && !edit) ? (
        <>
          <p className="auth-notice">
            {managed ? t('setup.storage.managed', { bucket: existing?.bucket ?? '' }) : t('setup.storage.connected', { bucket: existing?.bucket ?? '' })}
          </p>
          <div className="auth-actions">
            {!managed && <Button onClick={() => setEdit(true)}>{t('setup.storage.change')}</Button>}
            <Button variant="primary" size="lg" onClick={() => navigate('/setup/done')}>
              {t('action.continue')}
            </Button>
          </div>
        </>
      ) : (
        <>
          <StorageForm onSaved={() => navigate('/setup/done')} />
          <div className="auth-skip">
            <p id="skip-bucket">{t('setup.storage.skipNote')}</p>
            <Link to="/setup/done" aria-describedby="skip-bucket">
              {t('setup.storage.skip')}
            </Link>
          </div>
        </>
      )}
    </AuthLayout>
  )
}

function DoneStep() {
  const { t } = useTranslation()
  // The bucket step can be skipped, and this page can be opened by its address: ask rather than claim all is ready.
  const [bucket, setBucket] = useState<'loading' | 'connected' | 'missing' | 'unknown'>('loading')
  useEffect(() => {
    fetchStorage().then(
      (storage) => setBucket(storage.configured ? 'connected' : 'missing'),
      () => setBucket('unknown'),
    )
  }, [])
  if (bucket === 'loading') return <Splash />
  if (bucket === 'missing') {
    return (
      <AuthLayout title={t('setup.done.noBucketTitle')} lead={t('setup.done.noBucketLead')} focusKey="done-no-bucket" wide>
        <Progress step="done" skipped="storage" />
        <div className="auth-actions">
          <Link className="btn btn--primary btn--lg" to="/setup/storage">
            {t('admin.storage.connect')}
          </Link>
          <Link className="btn btn--secondary btn--lg" to="/">
            {t('setup.done.open')}
          </Link>
        </div>
      </AuthLayout>
    )
  }
  return (
    <AuthLayout title={t('setup.done.title')} lead={bucket === 'connected' ? t('setup.done.lead') : t('setup.done.unknownLead')} focusKey="done" wide>
      <Progress step="done" />
      <div className="auth-actions">
        <Link className="btn btn--primary btn--lg" to="/">
          {t('setup.done.open')}
        </Link>
        <Link className="btn btn--secondary" to="/admin/users">
          {t('setup.done.invite')}
        </Link>
      </div>
    </AuthLayout>
  )
}
