import { useTranslation } from 'react-i18next'
import { Link } from 'react-router'
import { StorageMeter } from '../../components/StorageMeter'
import { useUsage } from '../../storage/useUsage'
import { Loading } from '../../ui/Loading'
import { Panel } from './shared'

/** The signed-in user's space: total used with its breakdown, and the way to the Trash (the "more" menu on small screens). */
export function StorageSection() {
  const { t } = useTranslation()
  const { usage, error, available } = useUsage()
  if (!available) return null
  return (
    <Panel id="account-storage" title={t('storage.title')}>
      {usage && <StorageMeter part={usage.library} />}
      {!usage && !error && <Loading label={t('storage.loading')} />}
      {error && <p className="field-error" role="alert">{t('storage.loadFailed')}</p>}
      <p className="panel-actions">
        <Link className="btn btn--secondary" to="/trash">
          {t('storage.openTrash')}
        </Link>
        <Link className="btn btn--secondary" to="/duplicates">
          {t('storage.reviewSimilar')}
        </Link>
      </p>
    </Panel>
  )
}
