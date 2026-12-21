import { useRef, useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { isApiError } from '../../api/http'
import { saveStorage, testStorage, type CheckReport, type StorageSettings } from '../../auth/api'
import { useForm } from '../../auth/useForm'
import { Button } from '../../ui/Button'
import { CheckField, ErrorSummary, SelectField, TextAreaField, TextField, type FormProblem } from '../../ui/Form'
import { ReportView } from './ReportView'

type Kind = 's3' | 's3-compatible' | 'gcs'

/** The connect-your-bucket form of the setup wizard: Test shows the probe report, Save only when nothing failed. */
export function StorageForm({ onSaved }: { onSaved: () => void }) {
  const { t } = useTranslation()
  const form = useForm()
  const [kind, setKind] = useState<Kind>('s3')
  const [bucket, setBucket] = useState('')
  const [prefix, setPrefix] = useState('')
  const [region, setRegion] = useState('')
  const [endpoint, setEndpoint] = useState('')
  const [pathStyle, setPathStyle] = useState(false)
  const [ambient, setAmbient] = useState(false)
  const [accessKeyId, setAccessKeyId] = useState('')
  const [secret, setSecret] = useState('')
  const [json, setJson] = useState('')
  const [report, setReport] = useState<{ report: CheckReport; snapshot: string } | null>(null)
  const [testing, setTesting] = useState(false)
  const reportRef = useRef<HTMLDivElement>(null)

  const settings = (): StorageSettings => {
    const base = { bucket: bucket.trim(), prefix: prefix.trim() }
    if (kind === 'gcs') {
      return { ...base, provider: 'gcs', pathStyle: false, credentials: ambient ? undefined : { serviceAccountJson: json.trim() } }
    }
    return {
      ...base,
      provider: 's3',
      region: region.trim() || null,
      endpoint: kind === 's3-compatible' ? endpoint.trim() : null,
      pathStyle: kind === 's3-compatible' && pathStyle,
      credentials: ambient ? undefined : { accessKeyId: accessKeyId.trim(), secretAccessKey: secret },
    }
  }
  const snapshot = () => JSON.stringify(settings())

  const validate = (): FormProblem[] => {
    const problems: FormProblem[] = []
    if (bucket.trim().length < 3) problems.push({ fieldId: 'bucket-name', message: t('storage.form.bucketRequired') })
    if (kind === 's3-compatible' && !/^https?:\/\/\S+$/i.test(endpoint.trim())) {
      problems.push({ fieldId: 'bucket-endpoint', message: t('storage.form.endpointRequired') })
    }
    if (!ambient) {
      if (kind === 'gcs') {
        if (!json.trim()) problems.push({ fieldId: 'bucket-json', message: t('storage.form.jsonRequired') })
      } else {
        if (!accessKeyId.trim()) problems.push({ fieldId: 'bucket-key', message: t('storage.form.keyRequired') })
        if (!secret) problems.push({ fieldId: 'bucket-secret', message: t('storage.form.secretRequired') })
      }
    }
    return problems
  }

  const show = (next: CheckReport, taken: string) => {
    setReport({ report: next, snapshot: taken })
    requestAnimationFrame(() => reportRef.current?.focus())
  }

  const runTest = (event?: FormEvent) => {
    event?.preventDefault()
    const taken = snapshot()
    void form.submit(validate, async () => {
      setTesting(true)
      try {
        show(await testStorage(settings()), taken)
      } finally {
        setTesting(false)
      }
    })
  }

  const save = () => {
    const taken = snapshot()
    void form.submit(validate, async () => {
      try {
        await saveStorage(settings())
      } catch (error) {
        // The server runs the checks again and refuses to save when one failed; it sends the report with it.
        if (isApiError(error) && error.code === 'storage_check_failed') {
          const failed = error.detail.report as CheckReport | undefined
          if (failed) show(failed, taken)
        }
        throw error
      }
      onSaved()
    })
  }

  const fresh = report !== null && report.snapshot === snapshot()
  const canSave = report !== null && fresh && report.report.canSave

  return (
    <form onSubmit={runTest} noValidate>
      <ErrorSummary problems={form.problems} attempt={form.attempt} />
      <SelectField
        id="bucket-kind"
        label={t('storage.form.provider')}
        value={kind}
        onChange={(value) => setKind(value as Kind)}
        options={[
          { value: 's3', label: t('storage.provider.s3') },
          { value: 's3-compatible', label: t('storage.provider.s3Compatible') },
          { value: 'gcs', label: t('storage.provider.gcs') },
        ]}
      />
      <TextField id="bucket-name" label={t('storage.form.bucket')} hint={t('storage.form.bucketHint')} value={bucket} onChange={(e) => setBucket(e.target.value)} error={form.fieldErrors['bucket-name']} autoComplete="off" />
      {kind === 's3-compatible' && (
        <TextField id="bucket-endpoint" type="url" label={t('storage.form.endpoint')} hint={t('storage.form.endpointHint')} value={endpoint} onChange={(e) => setEndpoint(e.target.value)} error={form.fieldErrors['bucket-endpoint']} autoComplete="off" />
      )}
      {kind !== 'gcs' && (
        <TextField id="bucket-region" label={t('storage.form.region')} hint={t('storage.form.regionHint')} value={region} onChange={(e) => setRegion(e.target.value)} autoComplete="off" />
      )}
      {kind === 's3-compatible' && <CheckField label={t('storage.form.pathStyle')} checked={pathStyle} onChange={(e) => setPathStyle(e.target.checked)} />}
      <TextField id="bucket-prefix" label={t('storage.form.prefix')} hint={t('storage.form.prefixHint')} value={prefix} onChange={(e) => setPrefix(e.target.value)} autoComplete="off" />
      <CheckField label={t('storage.form.ambient')} checked={ambient} onChange={(e) => setAmbient(e.target.checked)} />
      {!ambient && kind !== 'gcs' && (
        <>
          <TextField id="bucket-key" label={t('storage.form.accessKeyId')} value={accessKeyId} onChange={(e) => setAccessKeyId(e.target.value)} error={form.fieldErrors['bucket-key']} autoComplete="off" />
          <TextField id="bucket-secret" type="password" label={t('storage.form.secretAccessKey')} value={secret} onChange={(e) => setSecret(e.target.value)} error={form.fieldErrors['bucket-secret']} autoComplete="off" />
        </>
      )}
      {!ambient && kind === 'gcs' && (
        <TextAreaField id="bucket-json" label={t('storage.form.serviceAccountJson')} hint={t('storage.form.serviceAccountHint')} value={json} onChange={(e) => setJson(e.target.value)} error={form.fieldErrors['bucket-json']} autoComplete="off" />
      )}
      <div className="auth-actions">
        <Button type="submit" disabled={form.pending}>
          {testing ? t('storage.form.testing') : t('storage.form.test')}
        </Button>
        <Button variant="primary" onClick={save} disabled={!canSave || form.pending}>
          {t('storage.form.save')}
        </Button>
      </div>
      <div ref={reportRef} tabIndex={-1} className="check-focus" aria-live="polite">
        {report && !fresh && <p className="auth-notice">{t('storage.form.changed')}</p>}
        {report && <ReportView report={report.report} />}
        {report && fresh && !report.report.canSave && <p className="field-error">{t('storage.form.cannotSave')}</p>}
        {report && fresh && report.report.canSave && report.report.overall !== 'ok' && <p className="auth-notice">{t('storage.form.warnings')}</p>}
      </div>
    </form>
  )
}
