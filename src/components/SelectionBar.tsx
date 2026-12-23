import { useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { Button } from '../ui/Button'
import { cx } from '../ui/cx'
import { Icon } from './Icon'

export type BarAction = {
  id: string
  label: string
  icon: string
  onSelect: () => void
  /** Shown as the main action (the album picker's Add). */
  primary?: boolean
  danger?: boolean
  /** Looks and answers as unavailable (kept in the toolbar so the keys still reach it); `hint` says why. */
  disabled?: boolean
  hint?: string
  /** It is under way: a spinner takes the icon's place and more clicks do nothing. */
  busy?: boolean
}

type Props = {
  count: number
  actions: BarAction[]
  onClear: () => void
}

/**
 * The bar over a selection (OP-040): a status line saying how many are selected, and a toolbar of actions. The
 * status line is a live region that stays in the page while nothing is selected, so the count is announced as it
 * changes; the toolbar is one tab stop, with arrow keys, Home and End moving between its buttons. Every button has
 * the 44px target; where the words do not all fit, the buttons show only their icons (the names stay for assistive
 * technology and as tooltips). How many actions there are depends on the page, so that is measured.
 */
export function SelectionBar({ count, actions, onClear }: Props) {
  const { t } = useTranslation()
  const [active, setActive] = useState(0)
  const refs = useRef<Array<HTMLButtonElement | null>>([])
  const barRef = useRef<HTMLDivElement>(null)
  const actionsRef = useRef<HTMLDivElement>(null)
  const words = `${count > 0 ? count : ''} ${actions.map((a) => a.label).join(' ')}`
  useLayoutEffect(() => {
    const bar = barRef.current
    const column = bar?.parentElement
    if (!bar || !column) return
    const fit = () => {
      const row = actionsRef.current
      if (!row) return
      const over = () => row.scrollWidth > row.clientWidth
      delete bar.dataset.icons
      delete bar.dataset.scrolls
      if (over()) bar.dataset.icons = ''
      if (over()) bar.dataset.scrolls = ''
    }
    fit()
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(fit)
    observer.observe(column)
    return () => observer.disconnect()
  }, [words])
  const total = actions.length + 1
  const current = Math.min(active, total - 1)

  // An action that empties the selection takes the toolbar away: focus goes back to the grid, not to nowhere.
  const used = useRef(false)
  useEffect(() => {
    if (count > 0 || !used.current) return
    used.current = false
    if (document.activeElement && document.activeElement !== document.body) return
    document.querySelector<HTMLElement>('[role="grid"] [tabindex="0"]')?.focus({ preventScroll: true })
  })

  function onKeyDown(e: KeyboardEvent<HTMLDivElement>) {
    const from = refs.current.findIndex((el) => el === document.activeElement)
    if (from < 0) return
    const to =
      e.key === 'ArrowRight' ? (from + 1) % total
      : e.key === 'ArrowLeft' ? (from - 1 + total) % total
      : e.key === 'Home' ? 0
      : e.key === 'End' ? total - 1
      : -1
    if (to < 0) return
    e.preventDefault()
    setActive(to)
    refs.current[to]?.focus()
  }

  const button = (index: number) => ({
    ref: (el: HTMLButtonElement | null) => {
      refs.current[index] = el
    },
    tabIndex: index === current ? 0 : -1,
    onFocus: () => {
      used.current = true
      setActive(index)
    },
  })

  return (
    <div ref={barRef} className={cx('selection-bar', count === 0 && 'is-empty')}>
      <p className="selection-bar__count" aria-live="polite" aria-atomic="true">
        {count > 0 && (
          <>
            <Icon name="check" />
            {t('selection.count', { count })}
          </>
        )}
      </p>
      {count > 0 && (
        <div ref={actionsRef} className="selection-bar__actions" role="toolbar" aria-label={t('selection.toolbar')} onKeyDown={onKeyDown}>
          {actions.map((action, index) => (
            <Button
              key={action.id}
              {...button(index)}
              variant="ghost"
              className={cx(action.primary && 'is-primary', action.danger && 'is-danger')}
              busy={action.busy}
              aria-disabled={action.disabled || undefined}
              title={(action.disabled && action.hint) || action.label}
              onClick={action.disabled ? undefined : action.onSelect}
            >
              <Icon name={action.icon} />
              <span className="selection-bar__label">{action.label}</span>
            </Button>
          ))}
          <Button {...button(actions.length)} variant="ghost" iconOnly aria-label={t('selection.clear')} onClick={onClear}>
            <Icon name="close" />
          </Button>
        </div>
      )}
    </div>
  )
}
