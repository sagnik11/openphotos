import { useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { isApiError } from '../../api/http'
import { fetchKeyRepair, repairKeys, type KeyRepairInfo, type StorageCredentials } from '../../auth/api'
import { authClient, callAuth } from '../../auth/client'
import { errorText, needsReauth } from '../../auth/errors'
import { useAuth } from '../../auth/session'
import { useAction } from '../../auth/useAction'
import { useForm } from '../../auth/useForm'
import { Button } from '../../ui/Button'
import { ErrorSummary, TextAreaField, TextField, type FormProblem } from '../../ui/Form'

/**
 * The way out when the database was replaced by an older copy of itself and the master key was rotated since: the
 * server's key fits the bucket and not the database. The owner signs in and has the keys read back from the bucket.
 */
export function KeyRepair() {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const [signIn, setSignIn] = useState(false)
  const [info, setInfo] = useState<KeyRepairInfo | null>(null)
  const act = useAction()

  const look = async () => {
    try {
      setInfo(await fetchKeyRepair())
      setSignIn(false)
    } catch (error) {
      if (!needsReauth(error) && !(isApiError(error) && error.status === 401)) throw error
      setSignIn(true)
    }
    setOpen(true)
  }

  return (
    <section aria-labelledby="key-repair">
      <h2 id="key-repair">{t('status.repair.title')}</h2>
      <p>{t('status.repair.when')}</p>
      <p>{t('status.repair.what')}</p>
      {act.error && <p className="field-error" role="alert">{act.error}</p>}
      {!open && (
        <Button onClick={() => void act.run(look)} busy={act.pending}>
          {t('status.repair.open')}
        </Button>
      )}
      {open && signIn && <OwnerSignIn onDone={look} />}
      {open && !signIn && info && <RepairForm info={info} onSignIn={() => setSignIn(true)} />}
    </section>
  )
}

function OwnerSignIn({ onDone }: { onDone: () => Promise<void> }) {
  const { t } = useTranslation()
  const form = useForm()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const onSubmit = (event: FormEvent) => {
    event.preventDefault()
    void form.submit(
      () => {
        const problems: FormProblem[] = []
        if (!email.trim()) problems.push({ fieldId: 'repair-email', message: t('signIn.emailRequired') })
        if (!password) problems.push({ fieldId: 'repair-password', message: t('signIn.passwordRequired') })
        return problems
      },
      async () => {
        await callAuth<unknown>((fetchOptions) => authClient.signIn.email({ email: email.trim(), password, fetchOptions }), { sessionCall: false })
        await onDone()
      },
    )
  }
  return (
    <form onSubmit={onSubmit} noValidate>
      <p>{t('status.repair.signIn')}</p>
      <ErrorSummary problems={form.problems} attempt={form.attempt} />
      <TextField id="repair-email" name="username" type="email" label={t('field.email')} autoComplete="username" inputMode="email" value={email} onChange={(e) => setEmail(e.target.value)} error={form.fieldErrors['repair-email']} />
      <TextField id="repair-password" name="password" type="password" label={t('field.password')} autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} error={form.fieldErrors['repair-password']} />
      <Button type="submit" variant="primary" busy={form.pending}>
        {t('signIn.submit')}
      </Button>
    </form>
  )
}

function RepairForm({ info, onSignIn }: { info: KeyRepairInfo; onSignIn: () => void }) {
  const { t } = useTranslation()
  const { refresh } = useAuth()
  const form = useForm()
  const [accessKeyId, setAccessKeyId] = useState('')
  const [secret, setSecret] = useState('')
  const [json, setJson] = useState('')
  const gcs = info.provider === 'gcs'

  const onSubmit = (event: FormEvent) => {
    event.preventDefault()
    void form.submit(
      () => {
        const problems: FormProblem[] = []
        if (!info.needsCredentials) return problems
        if (gcs && !json.trim()) problems.push({ fieldId: 'repair-json', message: t('storage.form.jsonRequired') })
        if (!gcs && !accessKeyId.trim()) problems.push({ fieldId: 'repair-access', message: t('storage.form.keyRequired') })
        if (!gcs && !secret) problems.push({ fieldId: 'repair-secret', message: t('storage.form.secretRequired') })
        return problems
      },
      async () => {
        const credentials: StorageCredentials = gcs ? { serviceAccountJson: json.trim() } : { accessKeyId: accessKeyId.trim(), secretAccessKey: secret }
        await repairKeys(info.needsCredentials ? credentials : undefined)
        await refresh({ restart: true })
      },
      (error) => {
        if (needsReauth(error)) onSignIn()
        const other = isApiError(error) && error.code === 'bucket_instance_mismatch'
        return [{ message: other ? t('status.repair.otherServer') : errorText(t, error) }]
      },
    )
  }
  return (
    <form onSubmit={onSubmit} noValidate>
      <ErrorSummary problems={form.problems} attempt={form.attempt} />
      <p>{t('status.repair.bucket', { bucket: info.bucket })}</p>
      {info.needsCredentials && <p>{t('status.repair.credentials')}</p>}
      {info.needsCredentials && gcs && (
        <TextAreaField id="repair-json" label={t('storage.form.serviceAccountJson')} value={json} onChange={(e) => setJson(e.target.value)} error={form.fieldErrors['repair-json']} autoComplete="off" />
      )}
      {info.needsCredentials && !gcs && (
        <>
          <TextField id="repair-access" label={t('storage.form.accessKeyId')} value={accessKeyId} onChange={(e) => setAccessKeyId(e.target.value)} error={form.fieldErrors['repair-access']} autoComplete="off" />
          <TextField id="repair-secret" type="password" label={t('storage.form.secretAccessKey')} value={secret} onChange={(e) => setSecret(e.target.value)} error={form.fieldErrors['repair-secret']} autoComplete="off" />
        </>
      )}
      <Button type="submit" variant="primary" busy={form.pending} busyText={t('status.repair.working')}>
        {t('status.repair.submit')}
      </Button>
    </form>
  )
}
