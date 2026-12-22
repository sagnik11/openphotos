import { formatNumber } from '../i18n/format'
import { cx } from '../ui/cx'

type Props = {
  label: string
  /** Items this value would give; a value with none is disabled unless it is chosen. Unknown while counts load. */
  count?: number
  checked: boolean
  onToggle: () => void
  type?: 'checkbox' | 'radio'
  name?: string
}

/** One value of a facet: a native checkbox (or radio), so Space toggles it and its checked state is announced. */
export function FacetOption({ label, count, checked, onToggle, type = 'checkbox', name }: Props) {
  const disabled = count === 0 && !checked
  return (
    <label className={cx('facet-option', disabled && 'is-disabled')}>
      <input type={type} name={name} checked={checked} disabled={disabled} onChange={onToggle} />
      <span className="facet-option__label">{label}</span>
      {count !== undefined && <span className="facet-option__count">{formatNumber(count)}</span>}
    </label>
  )
}
