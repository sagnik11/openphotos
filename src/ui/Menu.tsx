import { useEffect, useRef, useState, type KeyboardEvent, type ReactNode } from 'react'
import { Button, IconButton, type ButtonVariant } from './Button'
import { cx } from './cx'
import { Popover } from './Popover'

export type MenuItem = {
  id: string
  label: string
  icon?: ReactNode
  onSelect: () => void
  disabled?: boolean
  danger?: boolean
  /** Makes the item a radio-style choice (e.g. the current sort order). */
  checked?: boolean
  /** With `checked`: an on/off choice of its own (a column shown or not) rather than one of a set. */
  multiple?: boolean
}

type Props = {
  /** The trigger's text, or its accessible name when `hideLabel` is set. */
  label: string
  /** What the trigger shows, when that can be shorter than `label`: its words must start the label. */
  text?: ReactNode
  items: MenuItem[]
  icon?: ReactNode
  hideLabel?: boolean
  variant?: ButtonVariant
  align?: 'start' | 'end'
  className?: string
}

/**
 * A button that opens a menu of actions. Arrow keys, Home and End move between items (wrapping), a letter
 * jumps to the next item starting with it, Enter or Space activates, Esc and Tab close. Focus returns to the
 * button after a choice or Esc. Opening with ArrowDown or ArrowUp lands on the first or last item.
 */
export function Menu({ label, text, items, icon, hideLabel = false, variant = 'secondary', align, className }: Props) {
  const [open, setOpen] = useState(false)
  const [active, setActive] = useState(0)
  const itemRefs = useRef<Array<HTMLButtonElement | null>>([])
  const triggerRef = useRef<HTMLButtonElement | null>(null)
  const landOn = useRef<'first' | 'last'>('first')

  const enabled = items.map((item, index) => (item.disabled ? -1 : index)).filter((index) => index !== -1)

  function focusItem(index: number) {
    setActive(index)
    itemRefs.current[index]?.focus()
  }

  useEffect(() => {
    if (!open || enabled.length === 0) return
    focusItem(landOn.current === 'last' ? enabled[enabled.length - 1] : enabled[0])
    // Only when the menu opens: later renders must not steal focus.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open])

  function step(from: number, delta: number) {
    const position = enabled.indexOf(from)
    focusItem(enabled[(position + delta + enabled.length) % enabled.length])
  }

  function onPanelKeyDown(e: KeyboardEvent<HTMLDivElement>) {
    if (e.altKey || e.ctrlKey || e.metaKey) return
    const current = itemRefs.current.findIndex((el) => el === document.activeElement)
    const from = current === -1 ? active : current
    switch (e.key) {
      case 'ArrowDown':
        e.preventDefault()
        e.stopPropagation()
        step(from, 1)
        return
      case 'ArrowUp':
        e.preventDefault()
        e.stopPropagation()
        step(from, -1)
        return
      case 'Home':
        e.preventDefault()
        e.stopPropagation()
        focusItem(enabled[0])
        return
      case 'End':
        e.preventDefault()
        e.stopPropagation()
        focusItem(enabled[enabled.length - 1])
        return
      case 'Tab':
        setOpen(false)
        return
    }
    if (e.key.length === 1 && /\S/.test(e.key)) {
      const letter = e.key.toLocaleLowerCase()
      const order = [...enabled.filter((i) => i > from), ...enabled.filter((i) => i <= from)]
      const match = order.find((i) => items[i].label.toLocaleLowerCase().startsWith(letter))
      if (match !== undefined) {
        e.preventDefault()
        focusItem(match)
      }
    }
  }

  function choose(item: MenuItem) {
    setOpen(false)
    triggerRef.current?.focus()
    item.onSelect()
  }

  return (
    <Popover
      role="menu"
      open={open}
      onOpenChange={setOpen}
      align={align}
      className={className}
      onPanelKeyDown={onPanelKeyDown}
      trigger={({ ref, ...triggerProps }) => {
        const attach = (el: HTMLButtonElement | null) => {
          ref.current = el
          triggerRef.current = el
        }
        const onKeyDown = (e: KeyboardEvent<HTMLButtonElement>) => {
          if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return
          e.preventDefault()
          landOn.current = e.key === 'ArrowUp' ? 'last' : 'first'
          setOpen(true)
        }
        const onClick = () => {
          landOn.current = 'first'
          triggerProps.onClick()
        }
        return hideLabel ? (
          <IconButton {...triggerProps} ref={attach} aria-label={label} onKeyDown={onKeyDown} onClick={onClick}>
            {icon}
          </IconButton>
        ) : (
          <Button {...triggerProps} ref={attach} variant={variant} aria-label={text ? label : undefined} title={text ? label : undefined} onKeyDown={onKeyDown} onClick={onClick}>
            {icon}
            {text ?? label}
          </Button>
        )
      }}
    >
      {items.map((item, index) => (
        <button
          key={item.id}
          ref={(el) => {
            itemRefs.current[index] = el
          }}
          type="button"
          role={item.checked === undefined ? 'menuitem' : item.multiple ? 'menuitemcheckbox' : 'menuitemradio'}
          aria-checked={item.checked}
          disabled={item.disabled}
          tabIndex={index === active ? 0 : -1}
          className={cx('menu__item', item.danger && 'menu__item--danger')}
          onClick={() => choose(item)}
        >
          {item.icon}
          <span>{item.label}</span>
        </button>
      ))}
    </Popover>
  )
}
