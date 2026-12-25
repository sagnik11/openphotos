import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import '../i18n/ml'
import { useAction } from '../auth/useAction'
import { useAuth } from '../auth/session'
import { Button } from '../ui/Button'
import { Dialog } from '../ui/Dialog'
import { changeMine, changeServer, deleteStored, type DeleteScope, type MlWhat } from './api'
import type { MlDeleted } from './types'
import './ml.css'

type Props = {
  what: MlWhat
  /** Everybody on the server (the owner's switch), or the user's own library. */
  scope: DeleteScope
  /** Only deletes: the feature is off already, or the user asked for the deletion itself. */
  deleteOnly?: boolean
  onClose: () => void
  /** It is off, and what was to be deleted is gone. Called when the user has read that and closes the dialog. */
  onStopped?: () => void
}

/** Where names, boxes and face pictures can still be after a deletion. */
function Unreached() {
  const { t } = useTranslation()
  return (
    <>
      <h3 className="ml-unreached">{t('ml.stop.backupsTitle')}</h3>
      <ul className="ml-deleted">
        <li>{t('ml.stop.backups.own')}</li>
        <li>{t('ml.stop.backups.versions')}</li>
        <li>{t('ml.stop.backups.outside')}</li>
      </ul>
    </>
  )
}

/**
 * Turning a feature off: with everything it stored (the server turns it off first, so nothing is made again), or
 * keeping that. It then says what was deleted.
 */
export function StopDialog({ what, scope, deleteOnly = false, onClose, onStopped }: Props) {
  const { t } = useTranslation()
  const { requireReauth } = useAuth()
  const act = useAction()
  const [deleted, setDeleted] = useState<MlDeleted | null>(null)
  const which = what !== 'people' ? what : scope === 'me' ? 'mine' : 'everybody'
  const finish = () => {
    onStopped?.()
    onClose()
  }
  const remove = () => void act.run(async () => setDeleted(await deleteStored(what, scope)), 'delete')
  const keep = async () => {
    if (await act.run(() => (scope === 'me' ? changeMine(false) : changeServer({ [what]: false })), 'keep')) finish()
  }

  if (deleted) {
    const parts = (['people', 'faces', 'pictures', 'vectors'] as const).filter((part) => deleted[part] > 0 && (what === 'people' || part === 'vectors'))
    return (
      <Dialog open onClose={finish} labelledBy="ml-stop-title" className="album-dialog">
        <h2 id="ml-stop-title">{t('ml.stop.doneTitle')}</h2>
        <div role="status">
          {parts.length > 0 ? (
            <>
              <p>{t('ml.stop.deleted')}</p>
              <ul className="ml-deleted">
                {parts.map((part) => (
                  <li key={part}>{t(`ml.stop.count.${what === 'search' ? 'photoVectors' : what === 'text' ? 'texts' : part}`, { count: deleted[part] })}</li>
                ))}
              </ul>
            </>
          ) : (
            <p>{t('ml.stop.nothing')}</p>
          )}
          {what === 'people' && <Unreached />}
        </div>
        <div className="dialog-actions">
          {/* What had the focus is gone with the first step. */}
          <Button variant="primary" onClick={finish} autoFocus>
            {t('ml.stop.close')}
          </Button>
        </div>
      </Dialog>
    )
  }
  return (
    <Dialog open onClose={act.pending ? () => {} : onClose} labelledBy="ml-stop-title" className="album-dialog">
      <h2 id="ml-stop-title">{deleteOnly ? t(`ml.stop.deleteTitle.${which}`) : t(`ml.stop.title.${which}`)}</h2>
      <p>
        {t(`ml.stop.body.${which}`)}
        {deleteOnly && ` ${t('ml.stop.alsoOff')}`}
      </p>
      {!deleteOnly && <p>{t('ml.stop.kept')}</p>}
      {what === 'people' ? <Unreached /> : <p>{t('ml.stop.again')}</p>}
      {act.reauth && (
        <div className="inline-alert" role="alert">
          <p>{t('reauth.body')}</p>
          <Button onClick={requireReauth}>{t('reauth.action')}</Button>
        </div>
      )}
      {act.error && (
        <p className="field-error" role="alert">
          {act.error}
        </p>
      )}
      <div className="dialog-actions ml-stop__actions">
        <Button variant="ghost" onClick={onClose} disabled={act.pending}>
          {t('action.cancel')}
        </Button>
        {!deleteOnly && (
          <Button onClick={() => void keep()} {...act.button('keep')} busyText={t('ml.stop.turningOff')}>
            {t('ml.stop.keep')}
          </Button>
        )}
        <Button variant={deleteOnly ? 'danger' : 'primary'} onClick={remove} {...act.button('delete')} busyText={t('busy.deleting')}>
          {deleteOnly ? t('ml.stop.deleteOnly') : t('ml.stop.delete')}
        </Button>
      </div>
    </Dialog>
  )
}
