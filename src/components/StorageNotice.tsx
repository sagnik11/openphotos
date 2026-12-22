import { useTranslation } from 'react-i18next'
import { Link } from 'react-router'
import { useIsOwner, useStorageText } from '../storage/storageText'
import type { StorageProblem } from '../upload/engine'

/** The way out, for the owner: only they can connect a bucket. The page is inside the app, so queued files stay queued. */
export function StorageAction({ problem }: { problem: StorageProblem }) {
  const { t } = useTranslation()
  if (!useIsOwner()) return null
  return (
    <Link className="btn btn--primary" to="/admin/storage">
      {problem === 'not_connected' ? t('admin.storage.connect') : t('noBucket.open')}
    </Link>
  )
}

/** Says, above the library, that photos cannot be added and what to do about it. */
export function StorageNotice({ problem }: { problem: StorageProblem }) {
  const text = useStorageText()(problem)
  return (
    <section className="page-banner" aria-labelledby="storage-notice-title">
      <div>
        <h2 id="storage-notice-title">{text.title}</h2>
        <p>{text.body}</p>
      </div>
      <StorageAction problem={problem} />
    </section>
  )
}
