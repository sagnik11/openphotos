import type { ButtonHTMLAttributes, ReactNode, Ref } from 'react'
import { cx } from './cx'
import { useDelayed } from './useDelayed'

export type ButtonVariant = 'primary' | 'secondary' | 'ghost' | 'danger'
/** Both sizes meet the 44 px minimum target; `lg` is for the main action on a touch screen. */
export type ButtonSize = 'md' | 'lg'

type BaseProps = Omit<ButtonHTMLAttributes<HTMLButtonElement>, 'aria-label'> & {
  variant?: ButtonVariant
  size?: ButtonSize
  ref?: Ref<HTMLButtonElement>
  /**
   * What the button does is under way: more clicks do nothing (it keeps the focus, so it is not `disabled`), and
   * after a moment it shows a spinner and `busyText`.
   */
  busy?: boolean
  /** What is happening, instead of the button's own text ("Saving…"). */
  busyText?: string
  children: ReactNode
}

/** A button with visible text. `aria-label` is optional because the text names it. */
type TextButtonProps = BaseProps & { iconOnly?: false; 'aria-label'?: string }
/** A button with only an icon. It has no text, so the type demands an accessible name. */
type IconOnlyButtonProps = BaseProps & { iconOnly: true; 'aria-label': string }

export type ButtonProps = TextButtonProps | IconOnlyButtonProps

export function Button({
  variant = 'secondary',
  size = 'md',
  iconOnly = false,
  type = 'button',
  className,
  busy = false,
  busyText,
  onClick,
  children,
  ...rest
}: ButtonProps) {
  const showBusy = useDelayed(busy)
  return (
    <button
      {...rest}
      type={type}
      aria-disabled={busy || rest['aria-disabled']}
      // Stops a submit too: Enter in a field clicks the form's submit button.
      onClick={busy ? (e) => e.preventDefault() : onClick}
      className={cx('btn', `btn--${variant}`, size === 'lg' && 'btn--lg', iconOnly && 'btn--icon', busy && 'btn--busy', className)}
    >
      {showBusy && <span className="spinner" aria-hidden="true" />}
      {showBusy && busyText ? busyText : showBusy && iconOnly ? null : children}
    </button>
  )
}

export type IconButtonProps = Omit<IconOnlyButtonProps, 'iconOnly'>

/** An icon-only Button. The child is the icon; `aria-label` is required by the type. */
export function IconButton(props: IconButtonProps) {
  return <Button variant="ghost" {...props} iconOnly />
}
