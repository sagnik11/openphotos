import type { HTMLAttributes } from 'react'
import { cx } from './cx'

/** Text for assistive technology only. Still in the layout flow of its parent for reading order. */
export function VisuallyHidden({ className, ...rest }: HTMLAttributes<HTMLSpanElement>) {
  return <span {...rest} className={cx('sr-only', className)} />
}
