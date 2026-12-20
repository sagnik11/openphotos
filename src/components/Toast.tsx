import { Icon } from './Icon'

export function Toast({ message }: { message: string }) {
  return (
    <div className="toast" role="status">
      <Icon name="check" />
      {message}
    </div>
  )
}
