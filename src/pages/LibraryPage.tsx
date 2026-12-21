import { useEffect, useMemo, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { Link, useNavigate, useParams } from 'react-router'
import { AlbumPicker, DeleteAlbum, RenameAlbum } from '../components/AlbumDialogs'
import { AlbumRow } from '../components/AlbumRow'
import { EmptyState } from '../components/EmptyState'
import { PhotoGrid } from '../components/PhotoGrid'
import { SelectionBar } from '../components/SelectionBar'
import { SaveError } from '../components/Toast'
import { Viewer } from '../components/Viewer'
import { useQuerySearch } from '../hooks/useQuerySearch'
import { useViewerParam } from '../hooks/useViewerParam'
import { sharePhoto } from '../share/sharePhoto'
import type { LibraryQuery, LibraryStore } from '../store/types'
import type { Photo, View } from '../types'
import { Button } from '../ui/Button'

export type LibraryContext = {
  store: LibraryStore
  /** The store's version: a new value re-renders the page with fresh reads. */
  version: number
  query: string
  setToast: (message: string) => void
  onAddPhotos: () => void
  onClearSearch: () => void
  /** Shown above the grid (the offer to upload a 0.1.0 library). */
  banner?: ReactNode
}

type Props = LibraryContext & { view: View }

type AlbumDialog = 'pick' | 'rename' | 'delete' | null

export function LibraryPage({ view, store, query, banner, ...actions }: Props) {
  const { setToast } = actions
  const { t } = useTranslation()
  const navigate = useNavigate()
  const { albumId } = useParams()
  const album = view === 'albums' && albumId !== undefined ? albumId : null
  const search = useQuerySearch()
  const viewer = useViewerParam()
  const [selected, setSelected] = useState<string[]>([])
  const [dialog, setDialog] = useState<AlbumDialog>(null)

  const listQuery = useMemo<LibraryQuery>(() => ({ view, album, query }), [view, album, query])
  useEffect(() => store.open(listQuery), [store, listQuery])

  // The Albums view lists album cards; a photo grid only appears once an album is chosen.
  const albumList = view === 'albums' && album === null
  const list = store.list(listQuery)
  const visible = list.photos
  const albums = store.albums()
  const albumInfo = album !== null ? albums.find((a) => a.id === album) : undefined
  // The viewer shows whatever the library says about this id, so it can never go stale.
  // If the photo is removed (or the id is unknown), `active` is undefined and no viewer shows.
  const active = viewer.openId ? store.photo(viewer.openId) : undefined
  const activeIndex = active ? visible.findIndex((p) => p.id === active.id) : -1
  const prev = activeIndex > 0 ? visible[activeIndex - 1] : undefined
  const next = activeIndex >= 0 ? visible[activeIndex + 1] : undefined

  // A deep link to a photo that is not loaded yet; and paging on in the viewer as it nears the end.
  useEffect(() => {
    if (viewer.openId && !active) store.requestPhoto(viewer.openId)
  }, [store, viewer.openId, active])
  const nearEnd = activeIndex >= 0 && activeIndex >= visible.length - 3
  useEffect(() => {
    if (nearEnd && list.hasMore) store.loadMore(listQuery)
  }, [store, nearEnd, list.hasMore, listQuery])

  useEffect(
    () =>
      store.onNotice((notice) => {
        setToast(t(`library.notice.${notice}`))
      }),
    [store, setToast, t],
  )

  function remove(ids: string[]) {
    store.removePhotos(ids)
    setSelected([])
    if (viewer.openId) viewer.close()
    setToast(t('toast.removed'))
  }

  async function share(p: Photo) {
    try {
      const outcome = await sharePhoto(p)
      if (outcome === 'downloaded') setToast(t('toast.saved', { name: p.name }))
    } catch {
      setToast(t('toast.shareFailed'))
    }
  }

  const toggleSelect = (id: string) =>
    setSelected((s) => (s.includes(id) ? s.filter((x) => x !== id) : [...s, id]))

  const title = album !== null ? (store.albumName(album) ?? t('nav.albums')) : t(`nav.${view}`)
  const count = albumList ? albums.length : (list.total ?? visible.length)
  const editAlbums = store.canEditAlbums

  let body: ReactNode = null
  if (!albumList) {
    if (visible.length) {
      body = (
        <PhotoGrid
          photos={visible}
          selected={selected}
          onOpen={(p) => viewer.open(p.id)}
          onToggleSelect={toggleSelect}
          onToggleFavorite={(id) => store.toggleFavorite(id)}
          onRetry={store.mode === 'server' ? (id) => void store.retry(id) : undefined}
          paging={store.mode === 'server' ? { hasMore: list.hasMore, onLoadMore: () => store.loadMore(listQuery) } : undefined}
        />
      )
    } else if (list.error) {
      body = (
        <div className="library-status" role="alert">
          <p>{t('library.loadFailed')}</p>
          <Button onClick={() => store.open(listQuery)}>{t('error.retry')}</Button>
        </div>
      )
    } else if (list.loading) {
      body = (
        <p className="library-status" role="status">
          {t('library.loading')}
        </p>
      )
    } else {
      body = <EmptyState query={query} onClearSearch={actions.onClearSearch} onAddPhotos={actions.onAddPhotos} />
    }
  }

  return (
    <section className="content">
      {store.saveError() && <SaveError message={store.saveError()!} />}
      {banner}
      <div className="section-heading">
        <div>
          {album !== null && (
            <Link className="back-link" to={{ pathname: '/albums', search }}>
              {t('library.backToAlbums')}
            </Link>
          )}
          <p className="eyebrow">{t('library.eyebrow')}</p>
          <h1>{title}</h1>
        </div>
        <p>
          {albumList
            ? t('library.albumCount', { count })
            : t('library.photoCount', { count })}
        </p>
      </div>
      {editAlbums && albumInfo && (
        <div className="album-tools">
          <Button variant="ghost" onClick={() => setDialog('rename')}>
            {t('albums.rename')}
          </Button>
          <Button variant="ghost" onClick={() => setDialog('delete')}>
            {t('albums.delete')}
          </Button>
        </div>
      )}
      {albumList && <AlbumRow albums={albums} />}
      {selected.length > 0 && (
        <SelectionBar
          count={selected.length}
          onRemove={() => remove(selected)}
          onClear={() => setSelected([])}
          onAddToAlbum={editAlbums ? () => setDialog('pick') : undefined}
          onRemoveFromAlbum={
            editAlbums && album !== null
              ? () =>
                  void store.removeFromAlbum(album, selected).then(
                    () => setSelected([]),
                    () => {},
                  )
              : undefined
          }
        />
      )}
      {body}
      {dialog === 'pick' && (
        <AlbumPicker
          albums={albums}
          count={selected.length}
          onClose={() => setDialog(null)}
          onPick={async (target) => {
            const added = await store.addToAlbum(target, selected)
            setSelected([])
            setToast(t('albums.added', { count: selected.length, name: added.name }))
          }}
        />
      )}
      {dialog === 'rename' && albumInfo && (
        <RenameAlbum album={albumInfo} onClose={() => setDialog(null)} onRename={(name) => store.renameAlbum(albumInfo.id, name)} />
      )}
      {dialog === 'delete' && albumInfo && (
        <DeleteAlbum
          album={albumInfo}
          onClose={() => setDialog(null)}
          onDelete={async () => {
            await store.deleteAlbum(albumInfo.id)
            void navigate({ pathname: '/albums', search })
          }}
        />
      )}
      {active && (
        <Viewer
          photo={active}
          hasPrev={!!prev}
          hasNext={!!next}
          onPrev={() => prev && viewer.step(prev.id)}
          onNext={() => next && viewer.step(next.id)}
          onFirst={() => visible[0] && viewer.step(visible[0].id)}
          onLast={() => visible.length > 0 && viewer.step(visible[visible.length - 1].id)}
          onClose={viewer.close}
          onFavorite={(id) => store.toggleFavorite(id)}
          onShare={share}
          onRemove={remove}
        />
      )}
    </section>
  )
}
