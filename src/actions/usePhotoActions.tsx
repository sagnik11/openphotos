import { useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { AlbumPicker, TrashConfirm } from '../components/AlbumDialogs'
import { downloadSelection, TooManyFiles, type DownloadTarget } from '../download'
import type { ToastInput } from '../hooks/useToast'
import type { LibraryStore } from '../store/types'

type Done = () => void
type Dialog = { kind: 'album'; ids: string[]; done?: Done } | { kind: 'trash'; ids: string[]; done?: Done } | null

/**
 * What can be done to photos, for the selection bar and the viewer alike (one implementation, so both behave the
 * same): favorite, add to an album, remove from the album, use as the album cover, download, and move to the trash.
 * `dialogs` holds the album picker and the trash confirmation; render it once on the page. `done` callbacks run
 * after an action went through (the page clears the selection, the viewer closes).
 */
export function usePhotoActions(store: LibraryStore, setToast: (toast: ToastInput) => void) {
  const { t } = useTranslation()
  const [dialog, setDialog] = useState<Dialog>(null)
  const server = store.mode === 'server'

  /** Favorite all of them, or, when all already are, unfavorite them all. */
  function favorite(ids: string[]) {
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

  const allFavorite = (ids: string[]) => ids.length > 0 && ids.every((id) => store.photo(id)?.favorite)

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

  async function download(target: DownloadTarget) {
    try {
      await downloadSelection(target, {
        photo: (id) => store.photo(id),
        albumPhotos: (albumId) => store.albumPhotos(albumId),
        onStart: (plan) => {
          if (plan.method !== 'direct') setToast(t(`download.started.${plan.method}`, { count: plan.files }))
        },
      })
    } catch (error) {
      setToast(error instanceof TooManyFiles ? t('download.tooMany', { count: error.files, limit: error.limit }) : t('download.failed'))
    }
  }

  return {
    favorite,
    allFavorite,
    /** Opens the album picker (server library only). */
    addToAlbum: (ids: string[], done?: Done) => setDialog({ kind: 'album', ids, done }),
    async removeFromAlbum(albumId: string, ids: string[], done?: Done) {
      try {
        await store.removeFromAlbum(albumId, ids)
        done?.()
        setToast(t('albums.removed', { count: ids.length, name: store.albumName(albumId) ?? '' }))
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
    dialogs: (
      <>
        {dialog?.kind === 'album' && (
          <AlbumPicker
            albums={store.albums()}
            count={dialog.ids.length}
            onClose={() => setDialog(null)}
            onPick={async (target) => {
              const added = await store.addToAlbum(target, dialog.ids)
              dialog.done?.()
              setToast(t('albums.added', { count: dialog.ids.length, name: added.name }))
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
