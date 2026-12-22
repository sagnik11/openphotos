import { useTranslation } from 'react-i18next'
import { useStorageText } from '../storage/storageText'
import type { StorageProblem } from '../upload/engine'
import { Button } from '../ui/Button'
import { Icon } from './Icon'
import { StorageAction } from './StorageNotice'

type Props = {
  query: string
  onClearSearch: () => void
  onAddPhotos: () => void
  /** Set while photos cannot be added: the empty library then says why instead of asking for photos. */
  storage?: StorageProblem | null
}

export function EmptyState({ query, onClearSearch, onAddPhotos, storage = null }: Props) {
  const { t } = useTranslation()
  const storageText = useStorageText()
  if (storage && !query) {
    const { title, body } = storageText(storage)
    return (
      <div className="empty">
        <Icon name="bucket" />
        <h2>{title}</h2>
        <p>{body}</p>
        <StorageAction problem={storage} />
      </div>
    )
  }
  return (
    <div className="empty">
      <Icon name={query ? 'search' : 'photos'} />
      <h2>{query ? t('empty.noResults.title') : t('empty.library.title')}</h2>
      <p>{query ? t('empty.noResults.body', { query }) : t('empty.library.body')}</p>
      {query ? (
        <Button onClick={onClearSearch}>{t('action.clearSearch')}</Button>
      ) : (
        <Button onClick={onAddPhotos}>{t('action.addPhotos')}</Button>
      )}
    </div>
  )
}
