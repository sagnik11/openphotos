import { useTranslation } from 'react-i18next'
import { Button } from '../ui/Button'
import { Dialog } from '../ui/Dialog'

type Props = {
  /** How many items (a RAW+JPEG pair counts once) the dialog names. */
  count: number
  onConfirm: () => void
  onClose: () => void
}

/**
 * Delete forever asks first: it names the count and says it cannot be undone. Focus starts on Cancel (the first
 * button), Escape cancels, and the native dialog traps Tab.
 */
export function PurgeConfirm({ count, onConfirm, onClose }: Props) {
  const { t } = useTranslation()
  return (
    <Dialog open onClose={onClose} labelledBy="purge-title" className="album-dialog">
      <h2 id="purge-title">{t('trash.purgeTitle', { count })}</h2>
      <p>{t('trash.purgeBody', { count })}</p>
      <div className="dialog-actions">
        <Button variant="ghost" onClick={onClose}>
          {t('action.cancel')}
        </Button>
        <Button
          variant="danger"
          onClick={() => {
            onClose()
            onConfirm()
          }}
        >
          {t('trash.deleteForever')}
        </Button>
      </div>
    </Dialog>
  )
}

/** Empty Trash deletes everything in it for good; the same rules as `PurgeConfirm`. */
export function EmptyTrashConfirm({ count, onConfirm, onClose }: Props) {
  const { t } = useTranslation()
  return (
    <Dialog open onClose={onClose} labelledBy="empty-trash-title" className="album-dialog">
      <h2 id="empty-trash-title">{t('trash.emptyTitle')}</h2>
      <p>{t('trash.emptyBody', { count })}</p>
      <div className="dialog-actions">
        <Button variant="ghost" onClick={onClose}>
          {t('action.cancel')}
        </Button>
        <Button
          variant="danger"
          onClick={() => {
            onClose()
            onConfirm()
          }}
        >
          {t('trash.emptyAction')}
        </Button>
      </div>
    </Dialog>
  )
}
