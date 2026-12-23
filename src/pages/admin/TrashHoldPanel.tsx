import { useState } from 'react'
import { Link } from 'react-router'
import { useTranslation } from 'react-i18next'
import { confirmTrash, type TrashHold } from '../../auth/api'
import { useAction } from '../../auth/useAction'
import { Button } from '../../ui/Button'
import { formatDate } from '../account/format'
import { Panel, ReauthPrompt } from '../account/shared'

/** After the database went back to an older copy: why the trash is not emptied by itself, and how to end that. */
export function TrashHoldPanel({ hold, onDone }: { hold: TrashHold; onDone: () => void }) {
  const { t } = useTranslation()
  const [sure, setSure] = useState(false)
  const act = useAction()

  const confirm = async () => {
    if (await act.run(() => confirmTrash(hold.signs))) onDone()
  }

  return (
    <Panel id="storage-trash" title={t('admin.storage.trash.title')}>
      <p className="field-error">
        {hold.setBackTo ? t('admin.storage.trash.setBackTo', { date: formatDate(hold.setBackTo) }) : t('admin.storage.trash.setBack')}
      </p>
      <p>{t('admin.storage.trash.why')}</p>
      {hold.waiting > 0 && <p>{t('admin.storage.trash.waiting', { count: hold.waiting, days: hold.retentionDays })}</p>}
      <p>
        {t('admin.storage.trash.look')} <Link to="/trash">{t('admin.storage.trash.open')}</Link>
      </p>
      {act.reauth && <ReauthPrompt />}
      {act.error && <p className="field-error" role="alert">{act.error}</p>}
      {sure ? (
        <>
          <p>{t('admin.storage.trash.sure', { days: hold.retentionDays })}</p>
          <div className="auth-actions">
            <Button variant="primary" onClick={() => void confirm()} busy={act.pending} busyText={t('admin.storage.trash.confirming')}>
              {t('admin.storage.trash.confirm')}
            </Button>
            <Button onClick={() => setSure(false)} disabled={act.pending}>{t('action.cancel')}</Button>
          </div>
        </>
      ) : (
        <div className="auth-actions">
          <Button onClick={() => setSure(true)}>{t('admin.storage.trash.inOrder')}</Button>
        </div>
      )}
    </Panel>
  )
}
