import { Icon } from './Icon'

type Props = {
  count: number
  onRemove: () => void
  onClear: () => void
}

export function SelectionBar({ count, onRemove, onClear }: Props) {
  return (
    <div className="selection-bar" role="status">
      <span>
        <Icon name="check" />
        {count} selected
      </span>
      <button onClick={onRemove}>
        <Icon name="trash" />
        Remove
      </button>
      <button aria-label="Clear selection" onClick={onClear}>
        <Icon name="close" />
      </button>
    </div>
  )
}
