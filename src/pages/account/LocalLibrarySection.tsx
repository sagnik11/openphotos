import { useSyncExternalStore } from 'react'
import { useTranslation } from 'react-i18next'
import { useNavigate } from 'react-router'
import { localPhotos, migrationMark, migrationSignal, reopenMigration } from '../../migrate/migration'
import { Button } from '../../ui/Button'
import { Panel } from './shared'

/** Photos this browser kept from before the server (0.1.0): re-opens the upload offer on the library page. */
export function LocalLibrarySection() {
  const { t } = useTranslation()
  const navigate = useNavigate()
  useSyncExternalStore(migrationSignal.subscribe, migrationSignal.getVersion)
  const count = localPhotos().length
  if (count === 0) return null
  const mark = migrationMark()
  return (
    <Panel id="account-local-library" title={t('migration.accountTitle')}>
      <p>{t('migration.accountBody', { count })}</p>
      <Button
        onClick={() => {
          reopenMigration()
          void navigate('/')
        }}
      >
        {mark === 'done' ? t('migration.accountAgain') : t('migration.upload')}
      </Button>
    </Panel>
  )
}
