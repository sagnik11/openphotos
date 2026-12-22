import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { MoveStep } from '../timeline/reorder'
import { Button } from '../ui/Button'
import { Dialog } from '../ui/Dialog'

const STEPS: readonly MoveStep[] = ['start', 'earlier', 'later', 'end']

/**
 * Moves the selected photos in album order without dragging (OP-041). It stays open, so several steps are one visit;
 * `onMove` answers with what happened, which is announced here.
 */
export function MoveDialog({ count, onMove, onClose }: { count: number; onMove: (step: MoveStep) => string; onClose: () => void }) {
  const { t } = useTranslation()
  const [said, setSaid] = useState('')
  return (
    <Dialog open onClose={onClose} labelledBy="album-move-title" className="album-dialog">
      <h2 id="album-move-title">{t('albums.order.title', { count })}</h2>
      <div className="move-steps">
        {STEPS.map((step) => (
          <Button key={step} onClick={() => setSaid(onMove(step))}>
            {t(`albums.order.step.${step}`)}
          </Button>
        ))}
      </div>
      <p>{t('albums.order.keys')}</p>
      <p role="status">{said}</p>
      <div className="dialog-actions">
        <Button variant="primary" onClick={onClose}>
          {t('filters.done')}
        </Button>
      </div>
    </Dialog>
  )
}
