import { useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import type { AlbumSummary } from '../types'
import { Button } from '../ui/Button'
import { Dialog } from '../ui/Dialog'
import { TextField } from '../ui/Form'

const MAX_NAME = 200

/** Adds the selection to an existing album or a new one. */
export function AlbumPicker({
  albums,
  count,
  onPick,
  onClose,
}: {
  albums: AlbumSummary[]
  count: number
  onPick: (target: { albumId: string } | { name: string }) => Promise<void>
  onClose: () => void
}) {
  const { t } = useTranslation()
  const [name, setName] = useState('')
  const [error, setError] = useState<string | undefined>()
  const [busy, setBusy] = useState(false)

  async function pick(target: { albumId: string } | { name: string }) {
    setBusy(true)
    try {
      await onPick(target)
      onClose()
    } catch {
      setBusy(false)
    }
  }

  function create(e: FormEvent) {
    e.preventDefault()
    const trimmed = name.trim()
    if (!trimmed) return setError(t('albums.nameRequired'))
    void pick({ name: trimmed })
  }

  return (
    <Dialog open onClose={onClose} labelledBy="album-picker-title" className="album-dialog">
      <h2 id="album-picker-title">{t('albums.addTitle', { count })}</h2>
      {albums.length > 0 && (
        <ul className="album-choices">
          {albums.map((album) => (
            <li key={album.id}>
              <Button variant="ghost" disabled={busy} onClick={() => void pick({ albumId: album.id })}>
                <b>{album.name}</b>
                <span>{t('library.photoCount', { count: album.count })}</span>
              </Button>
            </li>
          ))}
        </ul>
      )}
      <form onSubmit={create} noValidate>
        <TextField
          label={t('albums.newName')}
          value={name}
          maxLength={MAX_NAME}
          error={error}
          autoCapitalize="sentences"
          onChange={(e) => {
            setName(e.target.value)
            setError(undefined)
          }}
        />
        <div className="dialog-actions">
          <Button variant="ghost" onClick={onClose}>
            {t('action.cancel')}
          </Button>
          <Button type="submit" variant="primary" disabled={busy}>
            {t('albums.create')}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}

export function RenameAlbum({
  album,
  onRename,
  onClose,
}: {
  album: AlbumSummary
  onRename: (name: string) => Promise<void>
  onClose: () => void
}) {
  const { t } = useTranslation()
  const [name, setName] = useState(album.name)
  const [error, setError] = useState<string | undefined>()
  const [pending, setPending] = useState(false)

  async function submit(e: FormEvent) {
    e.preventDefault()
    // One rename at a time: a slow earlier request must not land after a later one.
    if (pending) return
    const trimmed = name.trim()
    if (!trimmed) return setError(t('albums.nameRequired'))
    setPending(true)
    try {
      await onRename(trimmed)
      onClose()
    } catch {
      // The store showed a notice; the dialog stays open to try again.
      setPending(false)
    }
  }

  return (
    <Dialog open onClose={onClose} labelledBy="album-rename-title" className="album-dialog">
      <h2 id="album-rename-title">{t('albums.renameTitle')}</h2>
      <form onSubmit={submit} noValidate>
        <TextField
          label={t('albums.name')}
          value={name}
          maxLength={MAX_NAME}
          error={error}
          autoCapitalize="sentences"
          readOnly={pending}
          onChange={(e) => {
            setName(e.target.value)
            setError(undefined)
          }}
        />
        <div className="dialog-actions">
          <Button variant="ghost" onClick={onClose}>
            {t('action.cancel')}
          </Button>
          <Button type="submit" variant="primary" disabled={pending}>
            {t('action.save')}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}

export function DeleteAlbum({
  album,
  onDelete,
  onClose,
}: {
  album: AlbumSummary
  onDelete: () => Promise<void>
  onClose: () => void
}) {
  const { t } = useTranslation()
  return (
    <Dialog open onClose={onClose} labelledBy="album-delete-title" className="album-dialog">
      <h2 id="album-delete-title">{t('albums.deleteTitle', { name: album.name })}</h2>
      <p>{t('albums.deleteBody')}</p>
      <div className="dialog-actions">
        <Button variant="ghost" onClick={onClose}>
          {t('action.cancel')}
        </Button>
        <Button
          variant="danger"
          onClick={() =>
            void onDelete().then(
              () => onClose(),
              () => {},
            )
          }
        >
          {t('albums.delete')}
        </Button>
      </div>
    </Dialog>
  )
}
