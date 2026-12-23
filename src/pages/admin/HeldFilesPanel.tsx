import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { startBringBack, type BringBack, type HeldFiles } from '../../auth/api'
import { useAction } from '../../auth/useAction'
import { ProgressBar } from '../../export/ProgressBar'
import { Button } from '../../ui/Button'
import { formatBytes } from '../../upload/format'
import { formatDate } from '../account/format'
import { Panel, ReauthPrompt } from '../account/shared'

const REASONS = ['duplicate', 'damaged', 'unknownLibrary', 'unknownKey', 'unknownType'] as const

/** Originals in the bucket that the database does not know, and the two ways to get them back. */
export function HeldFilesPanel({ held, run, onStarted }: { held: HeldFiles | null; run: BringBack | null; onStarted: () => void }) {
  const { t } = useTranslation()
  const [sure, setSure] = useState(false)
  const act = useAction()
  const running = run?.state === 'running'
  const stopped = run?.state === 'stopped'
  // What the last run left: second copies and damaged files would only be left again.
  const settled = !!run && !!held && run.state === 'done' && run.unknownKey === 0 && REASONS.reduce((sum, reason) => sum + run[reason], 0) >= held.count

  const start = async () => {
    if (await act.run(startBringBack)) {
      setSure(false)
      onStarted()
    }
  }

  return (
    <Panel id="storage-held" title={t('admin.storage.held.title')}>
      {held?.setBack && (
        <p className="field-error">
          {held.setBackTo ? t('admin.storage.held.setBackTo', { date: formatDate(held.setBackTo) }) : t('admin.storage.held.setBack')}
        </p>
      )}
      {run && running && <Running run={run} />}
      {run?.state === 'done' && <Result run={run} />}
      {stopped && <p className="field-error">{t('admin.storage.bring.stopped', { handled: run.handled, found: run.found })}</p>}
      {held && held.count > 0 && !running && !stopped && (
        <>
          <p>
            {t('admin.storage.held.count', {
              count: held.count,
              size: formatBytes(held.bytes),
              from: formatDate(held.firstAt),
              to: formatDate(held.lastAt),
            })}
          </p>
          <p>{t('admin.storage.held.why')}</p>
        </>
      )}
      {held?.backupId && !running && !settled && (
        <>
          <h3>{t('admin.storage.bring.allTitle')}</h3>
          <p>{t('admin.storage.bring.all', { date: formatDate(held.backupAt) })}</p>
          <p className="field-hint">{t('admin.storage.bring.allHow', { id: held.backupId })}</p>
        </>
      )}
      {((held && held.count > 0 && !settled) || stopped) && !running && (
        <>
          <h3>{held?.backupId ? t('admin.storage.bring.simpleTitle') : t('admin.storage.bring.onlyTitle')}</h3>
          <p>{t('admin.storage.bring.simple')}</p>
          <p>{t('admin.storage.bring.lost')}</p>
          {sure && <p>{t('admin.storage.bring.sure', { size: formatBytes(held?.bytes ?? 0) })}</p>}
          <div className="auth-actions">
            {stopped || sure ? (
              <Button variant="primary" onClick={() => void start()} busy={act.pending} busyText={t('admin.storage.bring.starting')}>
                {stopped ? t('admin.storage.bring.goOn') : t('admin.storage.bring.confirm')}
              </Button>
            ) : (
              <Button onClick={() => setSure(true)}>{t('admin.storage.bring.start')}</Button>
            )}
            {sure && !stopped && (
              <Button onClick={() => setSure(false)} disabled={act.pending}>
                {t('action.cancel')}
              </Button>
            )}
          </div>
        </>
      )}
      {act.reauth && <ReauthPrompt />}
      {act.error && <p className="field-error" role="alert">{act.error}</p>}
      {held && <p className="field-hint">{t('admin.storage.held.checked', { date: formatDate(held.checkedAt) })}</p>}
    </Panel>
  )
}

function Running({ run }: { run: BringBack }) {
  const { t } = useTranslation()
  if (run.found === 0) return <p>{t('admin.storage.bring.looking')}</p>
  const text = t('admin.storage.bring.progress', {
    handled: run.handled,
    found: run.found,
    done: formatBytes(run.handledBytes),
    total: formatBytes(run.foundBytes),
  })
  return (
    <>
      <p>{text}</p>
      <ProgressBar label={t('admin.storage.bring.running')} value={run.handledBytes} total={run.foundBytes} />
      <p className="field-hint">{t('admin.storage.bring.leave')}</p>
    </>
  )
}

function Result({ run }: { run: BringBack }) {
  const { t } = useTranslation()
  const left = REASONS.filter((reason) => run[reason] > 0)
  return (
    <>
      <p>{t('admin.storage.bring.added', { count: run.added, date: formatDate(run.finishedAt) })}</p>
      {run.added > 0 && <p>{t('admin.storage.bring.album', { date: run.startedAt.slice(0, 10) })}</p>}
      {left.length > 0 && (
        <>
          <p>{t('admin.storage.bring.left')}</p>
          <ul>
            {left.map((reason) => (
              <li key={reason}>{t(`admin.storage.bring.reason.${reason}`, { count: run[reason] })}</li>
            ))}
          </ul>
        </>
      )}
    </>
  )
}
