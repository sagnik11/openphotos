import { useEffect, useRef, type KeyboardEvent, type ReactNode } from 'react'
import { cx } from './cx'
import { returnFocus } from './returnFocus'

type Props = {
  open: boolean
  /** Called for Esc, the backdrop (unless disabled) and any native close. The owner then sets `open` to false. */
  onClose: () => void
  /** The accessible name. Give a string, or `labelledBy` for a visible heading. */
  label?: string
  labelledBy?: string
  children: ReactNode
  className?: string
  /** Close when the backdrop (the dialog element itself, outside its content) is clicked. Default true. */
  closeOnBackdrop?: boolean
  /** `card` is the standard surface; `none` leaves the surface to the caller's class (e.g. the photo viewer). */
  surface?: 'card' | 'none'
  onKeyDown?: (e: KeyboardEvent<HTMLDialogElement>) => void
}

/**
 * A modal built on the native `<dialog>` and `showModal()`, which gives the browser's focus trap, inert
 * background and top layer. Focus goes to the first focusable element on open and returns to the element
 * that had it before, even if the dialog is unmounted while open.
 */
export function Dialog({
  open,
  onClose,
  label,
  labelledBy,
  children,
  className,
  closeOnBackdrop = true,
  surface = 'card',
  onKeyDown,
}: Props) {
  const ref = useRef<HTMLDialogElement>(null)
  const closeRef = useRef(onClose)
  useEffect(() => {
    closeRef.current = onClose
  })

  useEffect(() => {
    const dialog = ref.current
    if (!dialog || !open) return
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const sync = () => closeRef.current()
    dialog.addEventListener('close', sync)
    dialog.addEventListener('cancel', sync)
    if (!dialog.open) dialog.showModal()
    return () => {
      // Detach first so tearing down (including StrictMode's double effect) never closes React state.
      dialog.removeEventListener('close', sync)
      dialog.removeEventListener('cancel', sync)
      if (dialog.open) dialog.close()
      if (opener?.isConnected) {
        // Not useless: reading a size updates the style. Until then WebKit still treats the page behind the closed
        // dialog as inert and now and then refuses the focus, which is then lost to the body.
        void document.body.offsetHeight
        opener.focus()
      }
      // The opener may be gone with what the dialog did. After the effects of this update, which may have their own say.
      queueMicrotask(returnFocus)
    }
  }, [open])

  return (
    <dialog
      ref={ref}
      className={cx('dialog', surface === 'card' && 'dialog--card', className)}
      aria-label={label}
      aria-labelledby={labelledBy}
      aria-modal="true"
      onKeyDown={onKeyDown}
      onClick={(e) => {
        if (closeOnBackdrop && e.target === e.currentTarget) onClose()
      }}
    >
      {children}
    </dialog>
  )
}
