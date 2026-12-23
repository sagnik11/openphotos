import { useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { Button } from '../ui/Button'
import { Dialog } from '../ui/Dialog'
import { TextField } from '../ui/Form'

const MAX_NAME = 200

/** "Save as smart album": a name for the current filter. `onSave` rejects when it could not be saved. */
export function SaveSmartAlbum({ onSave, onClose }: { onSave: (name: string) => Promise<void>; onClose: () => void }) {
  const { t } = useTranslation()
  const [name, setName] = useState('')
  const [error, setError] = useState<string | undefined>()
  const [busy, setBusy] = useState(false)

  async function submit(e: FormEvent) {
    e.preventDefault()
    if (busy) return
    const trimmed = name.trim()
    if (!trimmed) return setError(t('albums.nameRequired'))
    setBusy(true)
    try {
      await onSave(trimmed)
      onClose()
    } catch {
      // What was typed stays, to try again.
      setError(t('smart.saveFailed'))
      setBusy(false)
    }
  }

  return (
    <Dialog open onClose={onClose} labelledBy="smart-save-title" className="album-dialog">
      <h2 id="smart-save-title">{t('smart.save')}</h2>
      <p>{t('smart.saveBody')}</p>
      <form onSubmit={(e) => void submit(e)} noValidate>
        <TextField
          label={t('albums.name')}
          value={name}
          maxLength={MAX_NAME}
          error={error}
          autoCapitalize="sentences"
          autoFocus
          readOnly={busy}
          onChange={(e) => {
            setName(e.target.value)
            setError(undefined)
          }}
        />
        <div className="dialog-actions">
          <Button variant="ghost" onClick={onClose}>
            {t('action.cancel')}
          </Button>
          <Button type="submit" variant="primary" busy={busy} busyText={t('busy.saving')}>
            {t('action.save')}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}
