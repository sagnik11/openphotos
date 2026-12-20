import { Icon } from './Icon'

export function Toast({ message }: { message: string }) {
  return (
    <div className="toast" role="status">
      <Icon name="check" />
      {message}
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
