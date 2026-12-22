import { useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { AlbumPicker, TrashConfirm } from '../components/AlbumDialogs'
import { EditDateDialog } from '../components/EditDateDialog'
import type { DateEdit } from '../dates/edit'
import { isApiError } from '../api/http'
import { downloadSelection, TooManyFiles, type DownloadTarget } from '../download'
import { downloadErrorText } from '../download/foreign'
import type { ToastInput } from '../hooks/useToast'
import type { LibraryStore } from '../store/types'

type Done = () => void
type Dialog =
  | { kind: 'album'; ids: string[]; done?: Done }
  | { kind: 'trash'; ids: string[]; done?: Done }
  | { kind: 'date'; ids: string[]; done?: Done }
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

  /** Opens the date dialog; rows not loaded yet are fetched first (the preview reads the first photo's date). */
  async function editDate(ids: string[], done?: Done) {
    if (ids.length <= LOAD_BEFORE_ACTION && ids.some((id) => !store.photo(id))) await store.loadPhotos(ids)
    setDialog({ kind: 'date', ids, done })
  }

  async function applyDates(ids: string[], edit: DateEdit) {
    const outcome = await store.editDates(ids, edit)
    if (outcome.changed === 0) setToast(t('dates.none', { skipped: outcome.skipped }))
    else if (outcome.skipped > 0) setToast(t('dates.doneSkipped', { count: outcome.changed, skipped: outcome.skipped }))
    else if (edit.mode === 'revert') setToast(t('dates.reverted', { count: outcome.changed }))
    else setToast(t('dates.done', { count: outcome.changed }))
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
    favorite,
    allFavorite,
    /** Opens the album picker (server library only). */
    addToAlbum: (ids: string[], done?: Done) => setDialog({ kind: 'album', ids, done }),
    async removeFromAlbum(albumId: string, ids: string[], done?: Done) {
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
    },
    async setCover(albumId: string, id: string, done?: Done) {
      try {
        await store.setAlbumCover(albumId, id)
        done?.()
        setToast(t('albums.coverSet', { name: store.albumName(albumId) ?? '' }))
      } catch {
        // The store showed a notice.
      }
    },
    /** On a server: asks first, then moves to the trash. The browser-only library removes at once, as in 0.1.0. */
    moveToTrash(ids: string[], done?: Done) {
      if (!server) {
        trash(ids)
        return done?.()
      }
      setDialog({ kind: 'trash', ids, done })
    },
    download,
    /** Opens the "Edit date" dialog for photos (server library only). */
    editDate: (ids: string[], done?: Done) => void editDate(ids, done),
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
