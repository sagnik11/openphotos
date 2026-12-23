import { useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { ToastInput } from '../hooks/useToast'
import type { Photo } from '../types'
import { Button } from '../ui/Button'
import { Dialog } from '../ui/Dialog'
import { Loading } from '../ui/Loading'
import { sharePhoto, type ShareBlocked, type ShareOutcome } from './sharePhoto'

/** Getting the file for longer than this shows that it is being got, with a way to stop. */
const SHOW_WAIT_MS = 700

type Pending = { name: string; again?: ShareBlocked['again'] }

/**
 * The Share button of the viewer. A file that takes a while shows a dialog; when the browser no longer counts the
 * first tap (Safari, iPhone above all), the dialog asks for a second one. A dialog, because it has to be above the
 * viewer, which is one itself.
 */
export function useSharePhoto(setToast: (toast: ToastInput) => void) {
  const { t } = useTranslation()
  const [pending, setPending] = useState<Pending | null>(null)
  const running = useRef<AbortController | null>(null)
  useEffect(() => () => running.current?.abort(), [])

  const done = (name: string, outcome: ShareOutcome) => {
    if (outcome === 'downloaded') setToast(t('toast.saved', { name }))
  }

  async function share(photo: Photo) {
    if (running.current) return
    const ctl = new AbortController()
    running.current = ctl
    const slow = setTimeout(() => setPending({ name: photo.name }), SHOW_WAIT_MS)
    try {
      const outcome = await sharePhoto(photo, ctl.signal)
      if (ctl.signal.aborted) return
      if (typeof outcome === 'object') return setPending({ name: photo.name, again: outcome.again })
      setPending(null)
      done(photo.name, outcome)
    } catch {
      if (ctl.signal.aborted) return
      setPending(null)
      setToast(t('toast.shareFailed'))
    } finally {
      clearTimeout(slow)
      if (running.current === ctl) running.current = null
    }
  }

  const close = () => {
    running.current?.abort()
    running.current = null
    setPending(null)
  }

  const dialog = pending && (
    <Dialog open onClose={close} labelledBy="share-file-title" className="album-dialog">
      <h2 id="share-file-title">{t('action.share')}</h2>
      {pending.again ? <p role="status">{t('share.ready', { name: pending.name })}</p> : <Loading label={t('share.preparing', { name: pending.name })} />}
      <div className="dialog-actions">
        <Button variant="ghost" onClick={close}>
          {t('action.cancel')}
        </Button>
        {pending.again && (
          <Button
            variant="primary"
            onClick={() => {
              // In the tap itself: nothing may be awaited before the share sheet is asked for.
              pending.again!().then(
                (outcome) => done(pending.name, outcome),
                () => setToast(t('toast.shareFailed')),
              )
              setPending(null)
            }}
          >
            {t('share.send')}
          </Button>
        )}
      </div>
    </Dialog>
  )

  return { share: (photo: Photo) => void share(photo), dialog }
}
