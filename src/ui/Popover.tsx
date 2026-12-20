import {
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
  type FocusEvent,
  type KeyboardEvent,
  type ReactNode,
  type RefObject,
} from 'react'
import { cx } from './cx'

/** What the trigger element must spread onto its button. */
export type PopoverTriggerProps = {
  ref: RefObject<HTMLButtonElement | null>
  id: string
  'aria-haspopup': 'dialog' | 'menu'
  'aria-expanded': boolean
  'aria-controls': string | undefined
  onClick: () => void
}

type Props = {
  /** Renders the trigger. Spread the given props onto a button. */
  trigger: (props: PopoverTriggerProps) => ReactNode
  children: ReactNode
  /** `dialog` for free-form content (filters, pickers); `menu` is used by Menu. */
  role?: 'dialog' | 'menu'
  /** Accessible name of the panel. Without it the panel is named by its trigger. */
  label?: string
  /** Controlled state. Leave both out for an uncontrolled popover. */
  open?: boolean
  onOpenChange?: (open: boolean) => void
  align?: 'start' | 'end'
  className?: string
  panelClassName?: string
  onPanelKeyDown?: (e: KeyboardEvent<HTMLDivElement>) => void
  panelRef?: RefObject<HTMLDivElement | null>
}

/**
 * A button that shows a floating panel. Esc closes it and returns focus to the button; a press outside
 * closes it; moving focus out of it closes it. The panel is placed below the button with CSS only, so it
 * does not flip near the viewport edge (use `align="end"` for triggers at the right edge).
 */
export function Popover({
  trigger,
  children,
  role = 'dialog',
  label,
  open: controlledOpen,
  onOpenChange,
  align = 'start',
  className,
  panelClassName,
  onPanelKeyDown,
  panelRef,
}: Props) {
  const [innerOpen, setInnerOpen] = useState(false)
  const open = controlledOpen ?? innerOpen
  const rootRef = useRef<HTMLDivElement>(null)
  const triggerRef = useRef<HTMLButtonElement>(null)
  const triggerId = useId()
  const panelId = useId()

  const setOpen = useCallback(
    (next: boolean) => {
      if (controlledOpen === undefined) setInnerOpen(next)
      onOpenChange?.(next)
    },
    [controlledOpen, onOpenChange],
  )

  useEffect(() => {
    if (!open) return
    const onPointerDown = (e: PointerEvent) => {
      if (e.target instanceof Node && !rootRef.current?.contains(e.target)) setOpen(false)
    }
    document.addEventListener('pointerdown', onPointerDown)
    return () => document.removeEventListener('pointerdown', onPointerDown)
  }, [open, setOpen])

  function onKeyDown(e: KeyboardEvent<HTMLDivElement>) {
    if (e.key !== 'Escape' || !open) return
    // Handled here, so an enclosing dialog or viewer does not also close.
    e.preventDefault()
    e.stopPropagation()
    setOpen(false)
    triggerRef.current?.focus()
  }

  function onBlur(e: FocusEvent<HTMLDivElement>) {
    if (open && e.relatedTarget instanceof Node && !e.currentTarget.contains(e.relatedTarget)) setOpen(false)
  }

  return (
    <div ref={rootRef} className={cx('popover', className)} onKeyDown={onKeyDown} onBlur={onBlur}>
      {trigger({
        ref: triggerRef,
        id: triggerId,
        'aria-haspopup': role,
        'aria-expanded': open,
        'aria-controls': open ? panelId : undefined,
        onClick: () => setOpen(!open),
      })}
      {open && (
        <div
          ref={panelRef}
          id={panelId}
          role={role}
          aria-label={label}
          aria-labelledby={label ? undefined : triggerId}
          className={cx('popover__panel', align === 'end' && 'popover__panel--end', panelClassName)}
          onKeyDown={onPanelKeyDown}
        >
          {children}
        </div>
      )}
    </div>
  )
}
