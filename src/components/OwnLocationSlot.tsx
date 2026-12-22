import { useEffect, useId, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { errorText } from '../auth/errors'
import { sharingApi, type AlbumLocation, type LocationSettings, type SharingApi } from '../sharing/api'
import type { AlbumSummary } from '../types'
import { Button } from '../ui/Button'
import { Dialog } from '../ui/Dialog'
import { LocationChoice } from './LocationChoice'

/**
 * In the header of an album shared with the user: whether the others in it get the locations of the photos the user
 * added (OP-063). The album's owner decides only about their own photos, so this is each contributor's choice. Also
 * there for someone who can no longer add photos but whose earlier ones are still in the album.
 */
export function OwnLocationSlot({ album, api = sharingApi }: { album: AlbumSummary; api?: SharingApi }) {
  const { t } = useTranslation()
  const titleId = useId()
  const [open, setOpen] = useState(false)
  const [files, setFiles] = useState<AlbumLocation | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  // Again when photos come or go, and when the dialog opens (the background check may have finished meanwhile).
  useEffect(() => {
    let live = true
    api.ownLocation(album.id).then(
      (found) => live && setFiles(found),
      () => {},
    )
    return () => {
      live = false
    }
  }, [api, album.id, album.count, open])

  if (!files || (album.role !== 'contributor' && files.files === 0)) return null

  async function change(next: Partial<LocationSettings>) {
    setBusy(true)
    setError(null)
    try {
      setFiles(await api.setOwnLocation(album.id, next))
    } catch (problem) {
      setError(errorText(t, problem))
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <Button variant="ghost" onClick={() => setOpen(true)}>
        {t('shared.location.button')}
      </Button>
      {open && (
        <Dialog open onClose={() => setOpen(false)} labelledBy={titleId} className="share-dialog">
          <h2 id={titleId}>{t('shared.location.title', { name: album.name })}</h2>
          <LocationChoice
            value={{ includeLocation: files.includeLocation ?? false, sendUncleaned: files.sendUncleaned ?? false }}
            onChange={(next) => void change(next)}
            files={files}
            explain="everyone"
            disabled={busy}
          />
          {error && (
            <p className="share-dialog__error" role="alert">
              {error}
            </p>
          )}
          <div className="dialog-actions">
            <Button variant="primary" onClick={() => setOpen(false)}>
              {t('share.done')}
            </Button>
          </div>
        </Dialog>
      )}
    </>
  )
}
