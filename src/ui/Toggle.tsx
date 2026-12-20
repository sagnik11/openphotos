import type { ReactNode } from 'react'
import { cx } from './cx'
import { VisuallyHidden } from './VisuallyHidden'

type Props = {
  checked: boolean
  onChange: (checked: boolean) => void
  /** The visible name of the setting. */
  label: ReactNode
  /** Keep the label for assistive technology only, e.g. in a dense toolbar. */
  hideLabel?: boolean
  disabled?: boolean
  id?: string
  className?: string
}

/** An on/off switch for a setting that applies immediately. Space and Enter toggle it. */
export function Toggle({ checked, onChange, label, hideLabel = false, disabled, id, className }: Props) {
  return (
    <button
      type="button"
      role="switch"
      id={id}
      aria-checked={checked}
      disabled={disabled}
      className={cx('toggle', className)}
      onClick={() => onChange(!checked)}
    >
      <span className="toggle__track" aria-hidden="true">
        <span className="toggle__thumb" />
      </span>
      {hideLabel ? <VisuallyHidden>{label}</VisuallyHidden> : <span className="toggle__label">{label}</span>}
    </button>
  )
}
