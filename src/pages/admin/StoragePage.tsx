import { useCallback, useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Link } from 'react-router'
import { fetchDistance, fetchKeyStatus, fetchStorage, recheckStorage, type BackupHealth, type BucketKeys, type ServerDistance, type StorageConfig } from '../../auth/api'
import { errorText, needsReauth } from '../../auth/errors'
import { useAction } from '../../auth/useAction'
import { StorageMeter } from '../../components/StorageMeter'
import { useUsage } from '../../storage/useUsage'
import { Button } from '../../ui/Button'
import { Loading, LoadFailed } from '../../ui/Loading'
import { Panel, ReauthPrompt } from '../account/shared'
import { formatDate } from '../account/format'
import { ReportView } from '../storage/ReportView'
import { isR2Endpoint } from '../storage/r2'
import { StorageForm } from '../storage/StorageForm'
import { HeldFilesPanel } from './HeldFilesPanel'
import { hasHeldNews } from './heldNews'
import { TrashHoldPanel } from './TrashHoldPanel'

const PROGRESS_MS = 5000

/**
 * The connected bucket and its last checks, with Recheck; without one, the form that connects it (the setup wizard's).
 * Owner only. `onChanged` runs once a bucket is connected: files that wait for it can go.
 */
export function StoragePage({ onChanged }: { onChanged?: () => void }) {
  const { t } = useTranslation()
  const [config, setConfig] = useState<StorageConfig | null>(null)
  const [keys, setKeys] = useState<BucketKeys | null>(null)
  const [backup, setBackup] = useState<BackupHealth | null>(null)
  const [distance, setDistance] = useState<ServerDistance | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [reauth, setReauth] = useState(false)
  const [status, setStatus] = useState('')
  const check = useAction()
  const { usage } = useUsage()

  const load = useCallback(async () => {
    try {
      const storage = await fetchStorage()
      setConfig(storage)
      if (storage.configured) {
        const keyStatus = await fetchKeyStatus()
        setKeys(keyStatus.bucketKeys ?? null)
        setBackup(keyStatus.backup ?? null)
      }
      setLoadError(null)
      setReauth(false)
    } catch (error) {
      if (needsReauth(error)) setReauth(true)
      else setLoadError(errorText(t, error))
    }
  }, [t])

  useEffect(() => {
    void load()
  }, [load])

  const configured = config?.configured
  useEffect(() => {
    if (!configured) return
    let left = false
    fetchDistance().then(
      (found) => !left && setDistance(found),
      () => {}, // only told if it can be
    )
    return () => {
      left = true
    }
  }, [configured])

  const running = config?.bringBack?.state === 'running'
  useEffect(() => {
    if (!running) return
    const timer = setInterval(() => void load(), PROGRESS_MS)
    return () => clearInterval(timer)
  }, [running, load])

  const recheck = async () => {
    setStatus('')
    if (await check.run(async () => void (await recheckStorage()))) {
      setStatus(t('admin.storage.rechecked'))
      await load()
    }
  }

  const rows: [string, string][] = config?.configured
    ? [
        [
          t('admin.storage.provider'),
          config.provider === 'gcs' ? t('storage.provider.gcs') : isR2Endpoint(config.endpoint) ? t('storage.provider.r2') : t('storage.provider.s3'),
        ],
        [t('admin.storage.bucket'), config.bucket ?? ''],
        ...(config.prefix ? ([[t('admin.storage.prefix'), config.prefix]] as [string, string][]) : []),
        ...(config.region ? ([[t('admin.storage.region'), config.region]] as [string, string][]) : []),
        ...(config.endpoint ? ([[t('admin.storage.endpoint'), config.endpoint]] as [string, string][]) : []),
        [t('admin.storage.source'), t(`admin.storage.sources.${config.source}`)],
        [
          t('admin.storage.credentials'),
          config.credentials.stored ? t('admin.storage.credentialsStored', { hint: config.credentials.hint ?? '' }) : t('admin.storage.credentialsAmbient'),
        ],
        ...(config.lastCheckAt ? ([[t('admin.storage.lastCheck'), formatDate(config.lastCheckAt)]] as [string, string][]) : []),
        ...(distance?.location
          ? ([[t('admin.storage.server'), [distance.location, distance.region, distance.country].filter(Boolean).join(', ')]] as [string, string][])
          : []),
        ...(distance
          ? ([
              [
                t('admin.storage.distance'),
                distance.bucketMs === null
                  ? t('admin.storage.distanceDatabase', { database: distance.databaseMs })
                  : t('admin.storage.distanceBoth', { database: distance.databaseMs, bucket: distance.bucketMs }),
              ],
            ] as [string, string][])
          : []),
      ]
    : []

  return (
    <section className="content settings-page">
      <div className="section-heading">
        <div>
          <p className="eyebrow">{t('admin.eyebrow')}</p>
          <h1>{t('admin.storage.title')}</h1>
        </div>
        {config?.configured && (
          <Button variant="primary" onClick={() => void recheck()} busy={check.pending} busyText={t('admin.storage.rechecking')}>
            {t('admin.storage.recheck')}
          </Button>
        )}
      </div>
      {reauth || check.reauth ? <ReauthPrompt /> : null}
      {loadError && (
        <LoadFailed
          inline
          message={t('admin.storage.loadFailed', { reason: loadError })}
          onRetry={() => {
            setLoadError(null)
            void load()
          }}
        />
      )}
      {check.pending && <Loading label={t('storage.form.testingNote')} />}
      {!config && !loadError && !reauth && <Loading shape="rows" label={t('admin.storage.loading')} />}
      {check.error && <p className="field-error" role="alert">{check.error}</p>}
      {usage?.server && (
        <Panel id="storage-usage" title={t('storage.serverTitle')}>
          <StorageMeter part={usage.server} libraries={usage.server.libraries} />
        </Panel>
      )}
      {config && !config.configured && (
        <Panel id="storage-none" title={t('admin.storage.noneTitle')}>
          <p>{t('admin.storage.noneBody')}</p>
          <StorageForm
            onSaved={() => {
              setStatus(t('admin.storage.saved'))
              onChanged?.()
              void load()
            }}
          />
        </Panel>
      )}
      {config?.configured && (
        <>
          <Panel id="storage-summary" title={t('admin.storage.summary')}>
            <dl className="facts">
              {rows.map(([label, value]) => (
                <div key={label}>
                  <dt>{label}</dt>
                  <dd>{value}</dd>
                </div>
              ))}
            </dl>
            {config.locked && <p className="field-hint">{t('admin.storage.locked')}</p>}
          </Panel>
          {keys && (
            <Panel id="storage-keys" title={t('admin.storage.keys.title')}>
              <p className={keys.state === 'ok' ? undefined : 'field-error'}>{t(`admin.storage.keys.${keys.state}`, { count: keys.missing })}</p>
              {keys.problem === 'envelope_conflict' && <p>{t('error.code.envelope_conflict')}</p>}
              {keys.problem === 'bucket_instance_mismatch' && <p>{t('admin.storage.keys.otherServer')}</p>}
              <p className="field-hint">{t('admin.storage.keys.why')}</p>
              {keys.checkedAt && <p className="field-hint">{t('admin.storage.keys.checked', { date: formatDate(keys.checkedAt) })}</p>}
              <Link to="/admin/keys">{t('admin.storage.keys.manage')}</Link>
            </Panel>
          )}
          {backup && (
            <Panel id="storage-backup" title={t('admin.storage.backup.title')}>
              <p className={backup.state === 'ok' || backup.state === 'none' ? undefined : 'field-error'}>{t(`admin.storage.backup.${backup.state}`)}</p>
              {backup.problem === 'postgres_version_unsupported' && <p>{t('admin.storage.backup.version')}</p>}
              {backup.detail && <p className="field-hint">{t('admin.storage.backup.detail', { date: formatDate(backup.failedAt), detail: backup.detail })}</p>}
              {backup.lastSuccessAt && <p className="field-hint">{t('admin.storage.backup.last', { date: formatDate(backup.lastSuccessAt) })}</p>}
              {typeof backup.photosSince === 'number' && <p className="field-hint">{t('admin.storage.backup.since', { count: backup.photosSince })}</p>}
              <p className="field-hint">{t('admin.storage.backup.why')}</p>
            </Panel>
          )}
          {config.trashHold && (
            <TrashHoldPanel
              hold={config.trashHold}
              onDone={() => {
                setStatus(t('admin.storage.trash.done'))
                void load()
              }}
            />
          )}
          {hasHeldNews(config.heldFiles, config.bringBack) && (
            <HeldFilesPanel
              held={config.heldFiles ?? null}
              run={config.bringBack ?? null}
              onStarted={() => {
                setStatus(t('admin.storage.bring.started'))
                void load()
              }}
            />
          )}
          {config.report ? <ReportView report={config.report} headingLevel={2} /> : <p>{t('admin.storage.noReport')}</p>}
        </>
      )}
      <p role="status" className="sr-only">
        {status}
      </p>
    </section>
  )
}
