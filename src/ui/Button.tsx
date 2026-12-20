import type { ButtonHTMLAttributes, ReactNode, Ref } from 'react'
import { cx } from './cx'

export type ButtonVariant = 'primary' | 'secondary' | 'ghost' | 'danger'
/** Both sizes meet the 44 px minimum target; `lg` is for the main action on a touch screen. */
export type ButtonSize = 'md' | 'lg'

type BaseProps = Omit<ButtonHTMLAttributes<HTMLButtonElement>, 'aria-label'> & {
  variant?: ButtonVariant
  size?: ButtonSize
  ref?: Ref<HTMLButtonElement>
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
  ...rest
}: ButtonProps) {
  return (
    <button
      {...rest}
      type={type}
      className={cx('btn', `btn--${variant}`, size === 'lg' && 'btn--lg', iconOnly && 'btn--icon', className)}
    />
  )
}

export type IconButtonProps = Omit<IconOnlyButtonProps, 'iconOnly'>

/** An icon-only Button. The child is the icon; `aria-label` is required by the type. */
export function IconButton(props: IconButtonProps) {
  return <Button variant="ghost" {...props} iconOnly />
}
