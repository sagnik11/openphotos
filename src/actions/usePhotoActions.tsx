import { useRef, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { AlbumPicker, TrashConfirm } from '../components/AlbumDialogs'
import { EditDateDialog } from '../components/EditDateDialog'
import type { DateEdit } from '../dates/edit'
import { isApiError } from '../api/http'
import { errorText } from '../auth/errors'
import { downloadSelection, TooManyFiles, type DownloadTarget } from '../download'
import { downloadErrorText } from '../download/foreign'
import { Button } from '../ui/Button'
import { Dialog as Modal } from '../ui/Dialog'
import type { ToastInput } from '../hooks/useToast'
import type { LocationEdit } from '../locations/api'
import { LazyLocationDialog } from '../locations/LazyLocationDialog'
import type { LibraryStore } from '../store/types'
import { LazyTagsDialog } from '../tags/LazyTagsDialog'

type Done = () => void
/** Actions that show as busy where they were started. */
type Waiting = 'favorite' | 'date' | 'location' | 'download' | 'remove' | 'cover'
type Dialog =
  | { kind: 'album'; ids: string[]; done?: Done }
  | { kind: 'trash'; ids: string[]; done?: Done }
  | { kind: 'remove'; ids: string[]; done?: Done }
  | { kind: 'date'; ids: string[]; done?: Done }
  | { kind: 'location'; ids: string[]; done?: Done }
  | { kind: 'tags'; ids: string[]; done?: Done }
  | null

/**
 * What can be done to photos, for the selection bar and the viewer alike (one implementation, so both behave the
 * same): favorite, add to an album, remove from the album, use as the album cover, download, and move to the trash.
 * `dialogs` holds the album picker and the trash confirmation; render it once on the page. `done` callbacks run
 * after an action went through (the page clears the selection, the viewer closes).
 */
export type PhotoActionOptions = {
  /** Whether a photo whose row is not loaded is a favorite (the timeline's index knows). */
  isFavorite?: (id: string) => boolean | undefined
}

/** Rows are fetched before an action for selections up to this size (one request); bigger ones go by id. */
const LOAD_BEFORE_ACTION = 500

export function usePhotoActions(store: LibraryStore, setToast: (toast: ToastInput) => void, options: PhotoActionOptions = {}) {
  const { t } = useTranslation()
  const [dialog, setDialog] = useState<Dialog>(null)
  const server = store.mode === 'server'
  // What waits for the server without a dialog of its own to say so. One of each kind at a time.
  const [waiting, setWaiting] = useState<ReadonlySet<Waiting>>(new Set())
  const underWay = useRef(new Set<Waiting>())
  async function once(kind: Waiting, action: () => Promise<void>) {
    if (underWay.current.has(kind)) return
    underWay.current.add(kind)
    setWaiting(new Set(underWay.current))
    try {
      await action()
    } finally {
      underWay.current.delete(kind)
      setWaiting(new Set(underWay.current))
    }
  }

  /** Favorite all of them, or, when all already are, unfavorite them all. Rows not loaded yet are fetched first. */
  async function favorite(ids: string[]) {
    if (ids.some((id) => !store.photo(id))) await store.loadPhotos(ids)
    const photos = ids.map((id) => store.photo(id)).filter((p) => p !== undefined)
    const wanted = !photos.every((p) => p.favorite)
    let changed = 0
    for (const p of photos) {
      if (p.favorite === wanted) continue
      store.toggleFavorite(p.id)
      changed++
    }
    if (changed > 1) setToast(wanted ? t('favorites.added', { count: changed }) : t('favorites.removed', { count: changed }))
  }

  const allFavorite = (ids: string[]) => ids.length > 0 && ids.every((id) => store.photo(id)?.favorite ?? options.isFavorite?.(id) ?? false)

  function trash(ids: string[]) {
    store.removePhotos(ids)
    if (!server) return setToast(t('toast.removed'))
    setToast({
      message: t('trash.moved', { count: ids.length }),
      // Undo takes them back out of the trash (`POST /api/assets/restore`, OP-031).
      action: store.canRestore
        ? { label: t('action.undo'), onAction: () => void store.restorePhotos(ids).then(() => setToast(t('trash.restored', { count: ids.length })), () => {}) }
        : undefined,
    })
  }

  /** Opens the date or location dialog; rows not loaded yet are fetched first (they show what the photos have now). */
  async function edit(kind: 'date' | 'location', ids: string[], done?: Done) {
    if (ids.length <= LOAD_BEFORE_ACTION && ids.some((id) => !store.photo(id))) await store.loadPhotos(ids)
    setDialog({ kind, ids, done })
  }

  async function applyDates(ids: string[], edit: DateEdit) {
    const outcome = await store.editDates(ids, edit)
    if (outcome.changed === 0) setToast(t('dates.none', { skipped: outcome.skipped }))
    else if (outcome.skipped > 0) setToast(t('dates.doneSkipped', { count: outcome.changed, skipped: outcome.skipped }))
    else if (edit.mode === 'revert') setToast(t('dates.reverted', { count: outcome.changed }))
    else setToast(t('dates.done', { count: outcome.changed }))
  }

  /** `place` is what the position is called. Undo is offered when none of the photos had a location before. */
  async function applyLocation(ids: string[], change: LocationEdit, place: string | null, unlocated: boolean) {
    const { changed, skipped } = await store.editLocations(ids, change)
    const undo = () => store.editLocations(ids, { mode: 'remove' }).then(
      () => setToast(t('locations.undone', { count: ids.length })),
      (error: unknown) => setToast(errorText(t, error)),
    )
    if (skipped > 0 && changed === 0) setToast(t('locations.none', { skipped }))
    else if (changed === 0) setToast(t('locations.nothing'))
    else if (skipped > 0) setToast(t('locations.doneSkipped', { count: changed, skipped }))
    else if (change.mode === 'remove') setToast(t('locations.removed', { count: changed }))
    else if (change.mode === 'reset') setToast(t('locations.restored', { count: changed }))
    else
      setToast({
        message: place ? t('locations.doneAt', { count: changed, place }) : t('locations.done', { count: changed }),
        action: unlocated ? { label: t('action.undo'), onAction: () => void undo() } : undefined,
      })
  }

  async function download(target: DownloadTarget) {
    try {
      if (!('albumId' in target) && target.length <= LOAD_BEFORE_ACTION && target.some((id) => !store.photo(id))) await store.loadPhotos(target)
      await downloadSelection(target, {
        photo: (id) => store.photo(id),
        albumPhotos: (albumId) => store.albumPhotos(albumId),
        albumCount: (albumId) => store.album(albumId)?.count,
        onStart: (plan) => {
          if (plan.method === 'archive') setToast(t('download.started.archive', { count: plan.photos }))
          else if (plan.method === 'one-at-a-time') setToast(t('download.started.one-at-a-time', { count: plan.files }))
        },
        // With a button it stays long enough to read; the ZIP itself does not say what is missing.
        onLeftOut: (files) => setToast({ message: t('download.leftOut', { count: files }), action: { label: t('action.ok'), onAction: () => {} } }),
      })
    } catch (error) {
      if (error instanceof TooManyFiles) setToast(t('download.tooMany', { count: error.files, limit: error.limit }))
      // The server's own limit (OPENPHOTOS_DOWNLOAD_MAX_FILES) comes with the 413, so say what it is.
      else if (isApiError(error) && error.status === 413 && error.code === 'too_many_files' && typeof error.detail.limit === 'number')
        setToast(t('download.tooManyServer', { limit: error.detail.limit }))
      // Gone, refused, offline, too fast: the shared wording for that error; anything else is generic.
      else setToast(downloadErrorText(t, error))
    }
  }

  return {
    /** Whether this kind of action is waiting for the server. */
    busy: (kind: Waiting) => waiting.has(kind),
    favorite: (ids: string[]) => once('favorite', () => favorite(ids)),
    allFavorite,
    /** Opens the album picker (server library only). */
    addToAlbum: (ids: string[], done?: Done) => setDialog({ kind: 'album', ids, done }),
    removeFromAlbum: (albumId: string, ids: string[], done?: Done) => once('remove', async () => {
      const shared = (store.album(albumId)?.role ?? 'owner') !== 'owner'
      try {
        const removed = await store.removeFromAlbum(albumId, ids)
        done?.()
        const name = store.albumName(albumId) ?? ''
        // A contributor can take out only what they added; the server skips the rest (a pair may count twice).
        if (shared && removed === 0) setToast(t('shared.removeNoneOwn'))
        else if (shared && removed < ids.length) setToast(t('shared.removeSomeOwn', { count: removed, name }))
        else setToast(t('albums.removed', { count: ids.length, name }))
      } catch {
        // The store showed a notice.
      }
    }),
    setCover: (albumId: string, id: string, done?: Done) => once('cover', async () => {
      try {
        await store.setAlbumCover(albumId, id)
        done?.()
        setToast(t('albums.coverSet', { name: store.albumName(albumId) ?? '' }))
      } catch {
        // The store showed a notice.
      }
    }),
    /** On a server: asks first, then moves to the trash. The browser-only library removes at once, as in 0.1.0. */
    moveToTrash(ids: string[], done?: Done) {
      if (!server) {
        trash(ids)
        return done?.()
      }
      setDialog({ kind: 'trash', ids, done })
    },
    /**
     * The Delete key: as `moveToTrash`, except that the browser-only library asks first too, since a key is easy to
     * press by mistake and it has no trash.
     */
    removeByKey(ids: string[], done?: Done) {
      setDialog({ kind: server ? 'trash' : 'remove', ids, done })
    },
    download: (target: DownloadTarget) => once('download', () => download(target)),
    /** Opens the "Edit date" dialog for photos (server library only). */
    editDate: (ids: string[], done?: Done) => void once('date', () => edit('date', ids, done)),
    /** Opens the "Set location" dialog for photos (server library only). */
    setLocation: (ids: string[], done?: Done) => void once('location', () => edit('location', ids, done)),
    /** Opens the tags of photos (server library only). */
    editTags: (ids: string[], done?: Done) => setDialog({ kind: 'tags', ids, done }),
    /** Gives photos without a location this one at once (a day's suggestion). Resolves with whether it worked. */
    async placeAt(ids: string[], at: { lat: number; lon: number }, place: string): Promise<boolean> {
      try {
        await applyLocation(ids, { mode: 'set', lat: at.lat, lon: at.lon }, place, true)
        return true
      } catch (error) {
        setToast(errorText(t, error))
        return false
      }
    },
    dialogs: (
      <>
        {dialog?.kind === 'album' && (
          <AlbumPicker
            // The user's own, and those shared with them to add to.
            albums={[...store.albums(), ...store.sharedAlbums().albums.filter((a) => a.role === 'contributor')]}
            count={dialog.ids.length}
            onClose={() => setDialog(null)}
            onPick={async (target) => {
              const added = await store.addToAlbum(target, dialog.ids)
              dialog.done?.()
              setToast(t('albums.added', { count: dialog.ids.length, name: added.name }))
            }}
          />
        )}
        {dialog?.kind === 'date' && (
          <EditDateDialog
            photos={dialog.ids.map((id) => store.photo(id)).filter((p) => p !== undefined)}
            count={dialog.ids.length}
            onClose={() => setDialog(null)}
            onApply={async (edit) => {
              await applyDates(dialog.ids, edit)
              dialog.done?.()
            }}
          />
        )}
        {dialog?.kind === 'location' && (
          <LazyLocationDialog
            ids={dialog.ids}
            photos={dialog.ids.map((id) => store.photo(id)).filter((p) => p !== undefined)}
            onClose={() => setDialog(null)}
            onApply={async (change, place) => {
              const before = dialog.ids.map((id) => store.photo(id))
              await applyLocation(dialog.ids, change, place, before.every((p) => p !== undefined && !p.server?.location))
              dialog.done?.()
            }}
          />
        )}
        {dialog?.kind === 'tags' && (
          <LazyTagsDialog
            ids={dialog.ids}
            onClose={() => setDialog(null)}
            onSaved={(message) => {
              dialog.done?.()
              setToast(message)
            }}
          />
        )}
        {dialog?.kind === 'remove' && (
          <Modal open onClose={() => setDialog(null)} labelledBy="remove-title" className="album-dialog">
            <h2 id="remove-title">{t('selection.removeTitle', { count: dialog.ids.length })}</h2>
            <p>{t('selection.removeBody')}</p>
            <div className="dialog-actions">
              <Button variant="ghost" onClick={() => setDialog(null)}>
                {t('action.cancel')}
              </Button>
              <Button
                variant="danger"
                onClick={() => {
                  setDialog(null)
                  trash(dialog.ids)
                  dialog.done?.()
                }}
              >
                {t('action.remove')}
              </Button>
            </div>
          </Modal>
        )}
        {dialog?.kind === 'trash' && (
          <TrashConfirm
            count={dialog.ids.length}
            onClose={() => setDialog(null)}
            onConfirm={() => {
              trash(dialog.ids)
              dialog.done?.()
            }}
          />
        )}
      </>
    ) as ReactNode,
  }
}

export type PhotoActions = ReturnType<typeof usePhotoActions>
