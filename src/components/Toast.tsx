import type { ToastAction } from '../hooks/useToast'
import { Icon } from './Icon'

export function Toast({ message, action, onDismiss }: { message: string; action?: ToastAction; onDismiss?: () => void }) {
  return (
    <div className="toast" role="status">
      <Icon name="check" />
      {message}
      {action && (
        <button
          type="button"
          className="toast__action"
          onClick={() => {
            onDismiss?.()
            action.onAction()
          }}
        >
          {action.label}
        </button>
      )}
    </div>
  )
}

/** Stays on screen until saving works again, so a failed save is never silent. */
export function SaveError({ message }: { message: string }) {
  return (
    <p className="save-error" role="alert">
      {message}
    </p>
  )
}
