import { useTranslation } from 'react-i18next'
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
      <button onClick={onRemove}>
        <Icon name="trash" />
        {t('action.remove')}
      </button>
      <button aria-label={t('selection.clear')} onClick={onClear}>
        <Icon name="close" />
      </button>
    </div>
  )
}
