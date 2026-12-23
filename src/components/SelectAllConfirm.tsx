import { useTranslation } from 'react-i18next'
import type { Selection } from '../selection/useSelection'
import { Button } from '../ui/Button'
import { Dialog } from '../ui/Dialog'

/** Asks before "Select all" takes a very large number of photos, so the number is seen before anything is done. */
export function SelectAllConfirm({ selection }: { selection: Selection }) {
  const { t } = useTranslation()
  const count = selection.pendingAll
  if (count === null) return null
  return (
    <Dialog open onClose={selection.cancelAll} labelledBy="select-all-title" className="album-dialog">
      <h2 id="select-all-title">{t('selection.allTitle', { count })}</h2>
      <p>{t('selection.allBody', { count })}</p>
      <div className="dialog-actions">
        <Button variant="ghost" onClick={selection.cancelAll}>
          {t('action.cancel')}
        </Button>
        <Button variant="primary" onClick={selection.confirmAll}>
          {t('selection.allConfirm', { count })}
        </Button>
      </div>
    </Dialog>
  )
}
