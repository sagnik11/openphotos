import type { ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { Icon } from '../components/Icon'
import { cx } from './cx'

type Props = {
  /** The chip's text. A string, because the remove button's name is built from it. */
  label: string
  icon?: ReactNode
  /** When given, the chip shows a remove button named "Remove <label>". */
  onRemove?: () => void
  /** The filter was words of a search: what turns it back into them. */
  asText?: { words: string; onClick: () => void }
  className?: string
}

/** A compact tag, e.g. an active filter. Removable chips expose one clear, named button. */
export function Chip({ label, icon, onRemove, asText, className }: Props) {
  const { t } = useTranslation()
  return (
    <span className={cx('chip', className)}>
      {icon}
      <span className="chip__label">{label}</span>
      {asText && (
        <button type="button" className="chip__text" aria-label={t('chip.asTextOf', { words: asText.words })} onClick={asText.onClick}>
          {t('chip.asText')}
        </button>
      )}
      {onRemove && (
        <button type="button" className="chip__remove" aria-label={t('chip.remove', { label })} onClick={onRemove}>
          <Icon name="close" />
        </button>
      )}
    </span>
  )
}
