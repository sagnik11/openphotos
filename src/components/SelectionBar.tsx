import { useTranslation } from 'react-i18next'
import { Button, IconButton } from '../ui/Button'
import { Icon } from './Icon'

type Props = {
  count: number
  onRemove: () => void
  onClear: () => void
  /** Server library only. */
  onAddToAlbum?: () => void
  /** Server library, inside an album. */
  onRemoveFromAlbum?: () => void
}

export function SelectionBar({ count, onRemove, onClear, onAddToAlbum, onRemoveFromAlbum }: Props) {
  const { t } = useTranslation()
  return (
    <div className="selection-bar" role="status">
      <span>
        <Icon name="check" />
        {t('selection.count', { count })}
      </span>
      {onAddToAlbum && (
        <Button variant="ghost" onClick={onAddToAlbum}>
          <Icon name="album" />
          {t('selection.addToAlbum')}
        </Button>
      )}
      {onRemoveFromAlbum && (
        <Button variant="ghost" onClick={onRemoveFromAlbum}>
          <Icon name="close" />
          {t('selection.removeFromAlbum')}
        </Button>
      )}
      <Button variant="ghost" onClick={onRemove}>
        <Icon name="trash" />
        {t('action.remove')}
      </Button>
      <IconButton aria-label={t('selection.clear')} onClick={onClear}>
        <Icon name="close" />
      </IconButton>
    </div>
  )
}
