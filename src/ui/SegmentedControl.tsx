import { useRef, type KeyboardEvent, type ReactNode } from 'react'
import { cx } from './cx'
import { VisuallyHidden } from './VisuallyHidden'

export type SegmentOption<T extends string> = {
  value: T
  label: string
  icon?: ReactNode
}

type Props<T extends string> = {
  options: SegmentOption<T>[]
  value: T
  onChange: (value: T) => void
  /** Names the group, e.g. "View". */
  'aria-label': string
  /** Show icons only; the labels stay available to assistive technology. */
  hideLabels?: boolean
  className?: string
}

/**
 * Exactly one option is selected. Radio-group semantics: one tab stop, arrow keys move the selection and
 * focus together (wrapping), Home and End jump to the ends.
 */
export function SegmentedControl<T extends string>({
  options,
  value,
  onChange,
  'aria-label': ariaLabel,
  hideLabels = false,
  className,
}: Props<T>) {
  const refs = useRef<Array<HTMLButtonElement | null>>([])
  const selected = options.findIndex((o) => o.value === value)
  const tabStop = selected === -1 ? 0 : selected

  function move(to: number) {
    const next = options[(to + options.length) % options.length]
    onChange(next.value)
    refs.current[(to + options.length) % options.length]?.focus()
  }

  function onKeyDown(e: KeyboardEvent<HTMLDivElement>) {
    if (e.altKey || e.ctrlKey || e.metaKey) return
    const rtl = getComputedStyle(e.currentTarget).direction === 'rtl'
    const current = options.findIndex((o) => o.value === value)
    const from = current === -1 ? 0 : current
    let to: number
    switch (e.key) {
      case 'ArrowRight':
        to = from + (rtl ? -1 : 1)
        break
      case 'ArrowLeft':
        to = from + (rtl ? 1 : -1)
        break
      case 'ArrowDown':
        to = from + 1
        break
      case 'ArrowUp':
        to = from - 1
        break
      case 'Home':
        to = 0
        break
      case 'End':
        to = options.length - 1
        break
      default:
        return
    }
    e.preventDefault()
    move(to)
  }

  return (
    <div role="radiogroup" aria-label={ariaLabel} className={cx('segmented', className)} onKeyDown={onKeyDown}>
      {options.map((option, index) => (
        <button
          key={option.value}
          ref={(el) => {
            refs.current[index] = el
          }}
          type="button"
          role="radio"
          aria-checked={option.value === value}
          tabIndex={index === tabStop ? 0 : -1}
          className="segmented__option"
          onClick={() => onChange(option.value)}
        >
          {option.icon}
          {hideLabels ? <VisuallyHidden>{option.label}</VisuallyHidden> : <span>{option.label}</span>}
        </button>
      ))}
    </div>
  )
}
