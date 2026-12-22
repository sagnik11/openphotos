import { useTranslation } from 'react-i18next'
import type { PhotoState } from '../store/types'
import { Button } from '../ui/Button'
import { Dialog } from '../ui/Dialog'
import { useDelayed } from '../ui/useDelayed'
import { Icon } from './Icon'

/**
 * The viewer's place while the photo it was asked to open is not here yet: a link opened directly, or a step far ahead.
 * It says that the photo is loading, that it could not be loaded (with Try again), or that it is gone.
 */
export function ViewerWait({ state, onRetry, onClose }: { state: PhotoState; onRetry: () => void; onClose: () => void }) {
  const { t } = useTranslation()
  const settled = state === 'failed' || state === 'missing'
  const due = useDelayed(!settled)
  if (!settled && !due) return null
  return (
    <Dialog open surface="none" className="lightbox" label={t('viewer.wait.title')} onClose={onClose}>
      <div className="lightbox-shell">
        <header className="lightbox-bar">
          <Button iconOnly variant="ghost" className="lightbox-close" aria-label={t('viewer.close')} onClick={onClose}>
            <Icon name="close" />
          </Button>
        </header>
        <div className="lightbox-body">
          <div className="lightbox-media lightbox-state">
            {settled ? (
              <div className="lightbox-message" role="alert">
                <p>{state === 'missing' ? t('viewer.wait.missing') : t('viewer.loadFailed')}</p>
                {state === 'failed' && <Button onClick={onRetry}>{t('error.retry')}</Button>}
              </div>
            ) : (
              <p className="lightbox-message" role="status">
                <span className="spinner" aria-hidden="true" />
                {t('viewer.loading')}
              </p>
            )}
          </div>
        </div>
      </div>
    </Dialog>
  )
}
