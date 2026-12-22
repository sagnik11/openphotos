import { useTranslation } from 'react-i18next'
import { Button } from '../ui/Button'
import { useDelayed } from '../ui/useDelayed'

/**
 * A line over the viewer's stage: something is still loading (after a moment, with a spinner), or it did not load
 * (with Try again). What is on the stage stays visible and usable under it.
 */
export function StageNote({ text, onRetry }: { text: string; onRetry?: () => void }) {
  const { t } = useTranslation()
  const due = useDelayed(true)
  if (!due && !onRetry) return null
  return (
    <div className="stage-note" role={onRetry ? 'alert' : 'status'}>
      {!onRetry && <span className="spinner" aria-hidden="true" />}
      <span>{text}</span>
      {onRetry && (
        <Button variant="ghost" onClick={onRetry}>
          {t('error.retry')}
        </Button>
      )}
    </div>
  )
}
