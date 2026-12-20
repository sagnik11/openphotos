import { useTranslation } from 'react-i18next'
import { Button } from '../ui/Button'
import { Icon } from './Icon'

type Props = {
  query: string
  onClearSearch: () => void
  onAddPhotos: () => void
}

export function EmptyState({ query, onClearSearch, onAddPhotos }: Props) {
  const { t } = useTranslation()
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
