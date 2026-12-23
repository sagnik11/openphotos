import { useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import type { AlbumSummary } from '../types'
import { Button } from '../ui/Button'
import { Dialog } from '../ui/Dialog'
import { TextField } from '../ui/Form'
import { Icon } from './Icon'

const MAX_NAME = 200

type Target = { albumId: string } | { name: string }

/** The name field and buttons of a new album, shared by the picker and the New album dialog. */
function NewAlbumForm({
  busy,
  onCreate,
  onCancel,
  autoFocus,
}: {
  busy: boolean
  onCreate: (name: string) => void
  onCancel: () => void
  autoFocus?: boolean
}) {
  const { t } = useTranslation()
  const [name, setName] = useState('')
  const [error, setError] = useState<string | undefined>()

  function submit(e: FormEvent) {
    e.preventDefault()
    if (busy) return
    const trimmed = name.trim()
    if (!trimmed) return setError(t('albums.nameRequired'))
    onCreate(trimmed)
  }

  return (
    <form onSubmit={submit} noValidate>
      <TextField
        label={t('albums.newName')}
        value={name}
        maxLength={MAX_NAME}
        error={error}
        autoCapitalize="sentences"
        autoFocus={autoFocus}
        readOnly={busy}
        onChange={(e) => {
          setName(e.target.value)
          setError(undefined)
        }}
      />
      <div className="dialog-actions">
        <Button variant="ghost" onClick={onCancel}>
          {t('action.cancel')}
        </Button>
        <Button type="submit" variant="primary" busy={busy} busyText={t('busy.creating')}>
          {t('albums.create')}
        </Button>
      </div>
    </form>
  )
}

/**
 * Adds photos to an album: a list of the albums, each with its count, and "New album…", which asks for a name.
 * With no albums yet the name field shows at once.
 */
export function AlbumPicker({
  albums,
  count,
  onPick,
  onClose,
}: {
  albums: AlbumSummary[]
  count: number
  onPick: (target: Target) => Promise<void>
  onClose: () => void
}) {
  const { t } = useTranslation()
  const [creating, setCreating] = useState(albums.length === 0)
  const [busy, setBusy] = useState(false)
  /** The album being added to. */
  const [picked, setPicked] = useState<string | null>(null)

  async function pick(target: Target) {
    if (busy) return
    setBusy(true)
    setPicked('albumId' in target ? target.albumId : null)
    try {
      await onPick(target)
      onClose()
    } catch {
      // The store showed a notice; the dialog stays open to try again.
      setBusy(false)
    }
  }

  return (
    <Dialog open onClose={onClose} labelledBy="album-picker-title" className="album-dialog">
      <h2 id="album-picker-title">{t('albums.addTitle', { count })}</h2>
      {creating ? (
        <NewAlbumForm
          busy={busy}
          autoFocus={albums.length > 0}
          onCreate={(name) => void pick({ name })}
          onCancel={albums.length > 0 ? () => setCreating(false) : onClose}
        />
      ) : (
        <>
          <ul className="album-choices" aria-label={t('albums.choices')}>
            <li>
              <Button variant="ghost" className="album-choice--new" disabled={busy} onClick={() => setCreating(true)}>
                <Icon name="plus" />
                <b>{t('albums.newAlbumEllipsis')}</b>
              </Button>
            </li>
            {albums.map((album) => (
              <li key={album.id}>
                <Button variant="ghost" busy={picked === album.id && busy} busyText={t('albums.adding')} disabled={busy && picked !== album.id} onClick={() => void pick({ albumId: album.id })}>
                  <b>{album.name}</b>
                  <span>
                    {album.role === 'contributor' && album.ownerName ? `${t('albums.sharedBy', { name: album.ownerName })} · ` : ''}
                    {t('library.photoCount', { count: album.count })}
                  </span>
                </Button>
              </li>
            ))}
          </ul>
          <div className="dialog-actions">
            <Button variant="ghost" onClick={onClose}>
              {t('action.cancel')}
            </Button>
          </div>
        </>
      )}
    </Dialog>
  )
}

/** "New album" from the albums list: a name, then the (empty) album opens. */
export function NewAlbum({ onCreate, onClose }: { onCreate: (name: string) => Promise<void>; onClose: () => void }) {
  const { t } = useTranslation()
  const [busy, setBusy] = useState(false)
  async function create(name: string) {
    setBusy(true)
    try {
      await onCreate(name)
      onClose()
    } catch {
      setBusy(false)
    }
  }
  return (
    <Dialog open onClose={onClose} labelledBy="album-new-title" className="album-dialog">
      <h2 id="album-new-title">{t('albums.newTitle')}</h2>
      <NewAlbumForm busy={busy} onCreate={(name) => void create(name)} onCancel={onClose} />
    </Dialog>
  )
}

/** Move to Trash asks first; the photos leave every view and album. */
export function TrashConfirm({ count, onConfirm, onClose }: { count: number; onConfirm: () => void; onClose: () => void }) {
  const { t } = useTranslation()
  return (
    <Dialog open onClose={onClose} labelledBy="trash-title" className="album-dialog">
      <h2 id="trash-title">{t('trash.confirmTitle', { count })}</h2>
      <p>{t('trash.confirmBody', { count })}</p>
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
          {t('trash.confirm')}
        </Button>
      </div>
    </Dialog>
  )
}

export function RenameAlbum({
  album,
  onRename,
  onClose,
}: {
  album: Pick<AlbumSummary, 'name'>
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
          <Button type="submit" variant="primary" busy={pending} busyText={t('busy.saving')}>
            {t('action.save')}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}

export function DeleteAlbum({
  album,
  body,
  onDelete,
  onClose,
}: {
  album: Pick<AlbumSummary, 'name'>
  /** What deleting does, when it is not a usual album. */
  body?: string
  onDelete: () => Promise<void>
  onClose: () => void
}) {
  const { t } = useTranslation()
  const [pending, setPending] = useState(false)
  return (
    <Dialog open onClose={onClose} labelledBy="album-delete-title" className="album-dialog">
      <h2 id="album-delete-title">{t('albums.deleteTitle', { name: album.name })}</h2>
      <p>{body ?? t('albums.deleteBody')}</p>
      <div className="dialog-actions">
        <Button variant="ghost" onClick={onClose}>
          {t('action.cancel')}
        </Button>
        <Button
          variant="danger"
          busy={pending}
          busyText={t('busy.deleting')}
          onClick={() => {
            setPending(true)
            void onDelete().then(
              () => onClose(),
              // The store showed a notice; the dialog stays open to try again.
              () => setPending(false),
            )
          }}
        >
          {t('albums.delete')}
        </Button>
      </div>
    </Dialog>
  )
}

/** Leaving an album someone shared with the user: it disappears from Shared with me until they share it again. */
export function LeaveAlbum({
  album,
  onLeave,
  onClose,
}: {
  album: AlbumSummary
  onLeave: () => Promise<void>
  onClose: () => void
}) {
  const { t } = useTranslation()
  const [pending, setPending] = useState(false)
  return (
    <Dialog open onClose={onClose} labelledBy="album-leave-title" className="album-dialog">
      <h2 id="album-leave-title">{t('shared.leaveTitle', { name: album.name })}</h2>
      <p>{album.ownerName ? t('shared.leaveBody', { owner: album.ownerName }) : t('shared.leaveBodyAnon')}</p>
      <div className="dialog-actions">
        <Button variant="ghost" onClick={onClose}>
          {t('action.cancel')}
        </Button>
        <Button
          variant="danger"
          busy={pending}
          busyText={t('shared.leaving')}
          onClick={() => {
            setPending(true)
            void onLeave().then(
              () => onClose(),
              () => setPending(false),
            )
          }}
        >
          {t('shared.leave')}
        </Button>
      </div>
    </Dialog>
  )
}
