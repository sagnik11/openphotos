import { useTranslation } from 'react-i18next'
import { Button, IconButton } from '../ui/Button'
import { Icon } from './Icon'

type Props = {
  count: number
  onRemove: () => void
  onClear: () => void
}

export function SelectionBar({ count, onRemove, onClear }: Props) {
  const { t } = useTranslation()
  return (
    <div className="selection-bar" role="status">
      <span>
        <Icon name="check" />
        {t('selection.count', { count })}
      </span>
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
