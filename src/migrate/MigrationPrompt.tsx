import { useState, useSyncExternalStore } from 'react'
import { useTranslation } from 'react-i18next'
import { Button } from '../ui/Button'
import {
  clearLocalLibrary,
  localPhotos,
  migrationMark,
  migrationSignal,
  runMigration,
  setMigrationMark,
  type MigrationDeps,
  type MigrationProgress,
  type MigrationResult,
} from './migration'

type Phase =
  | { step: 'offer' }
  | { step: 'running'; progress: MigrationProgress }
  | { step: 'finished'; result: MigrationResult }

/**
 * Offered once, on a server, when this browser still holds a 0.1.0 library. "Not now" hides it until the Account
 * page re-opens it; after a complete upload it offers to remove the local copy.
 */
export function MigrationPrompt({ deps, onFinished }: { deps: MigrationDeps; onFinished: () => void }) {
  const { t } = useTranslation()
  useSyncExternalStore(migrationSignal.subscribe, migrationSignal.getVersion)
  const [phase, setPhase] = useState<Phase>({ step: 'offer' })
  const mark = migrationMark()
  const photos = localPhotos()

  if (phase.step === 'offer' && (mark !== null || photos.length === 0)) return null
  if (phase.step === 'finished' && mark === 'cleared') return null

  async function start() {
    setPhase({ step: 'running', progress: { total: photos.length, finished: 0 } })
    const result = await runMigration(photos, deps, (progress) => setPhase({ step: 'running', progress }))
    setPhase({ step: 'finished', result })
    onFinished()
  }

  return (
    <section className="migration-banner" aria-labelledby="migration-title">
      {phase.step === 'offer' && (
        <>
          <div>
            <h2 id="migration-title">{t('migration.title')}</h2>
            <p>{t('migration.offer', { count: photos.length })}</p>
          </div>
          <div className="actions">
            <Button variant="ghost" onClick={() => setMigrationMark('dismissed')}>
              {t('migration.notNow')}
            </Button>
            <Button variant="primary" onClick={() => void start()}>
              {t('migration.upload')}
            </Button>
          </div>
        </>
      )}
      {phase.step === 'running' && (
        <div>
          <h2 id="migration-title">{t('migration.title')}</h2>
          <p role="status">
            {t('migration.progress', { done: phase.progress.finished, total: phase.progress.total })}
          </p>
        </div>
      )}
      {phase.step === 'finished' && (
        <>
          <div>
            <h2 id="migration-title">{t('migration.title')}</h2>
            <p role="status">
              {phase.result.failed === 0 && !phase.result.incomplete
                ? t('migration.done', { count: phase.result.uploaded })
                : t('migration.partial', { failed: phase.result.failed, total: phase.result.total })}
            </p>
          </div>
          <div className="actions">
            {phase.result.failed === 0 && !phase.result.incomplete ? (
              <>
                <Button variant="ghost" onClick={() => setPhase({ step: 'offer' })}>
                  {t('migration.keep')}
                </Button>
                <Button variant="primary" onClick={clearLocalLibrary}>
                  {t('migration.clear')}
                </Button>
              </>
            ) : (
              <>
                <Button variant="ghost" onClick={() => setMigrationMark('dismissed')}>
                  {t('migration.notNow')}
                </Button>
                <Button variant="primary" onClick={() => void start()}>
                  {t('migration.tryAgain')}
                </Button>
              </>
            )}
          </div>
        </>
      )}
    </section>
  )
}
