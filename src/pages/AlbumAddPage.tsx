import { useEffect, useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Link, useNavigate, useParams } from 'react-router'
import { EmptyState } from '../components/EmptyState'
import { NotFound } from '../components/NotFound'
import { PhotoGrid } from '../components/PhotoGrid'
import { SelectionBar } from '../components/SelectionBar'
import { useQuerySearch } from '../hooks/useQuerySearch'
import { SelectAllConfirm } from '../components/SelectAllConfirm'
import { useSelection, useSelectionShortcuts } from '../selection/useSelection'
import type { LibraryQuery } from '../store/types'
import { Loading, LoadFailed } from '../ui/Loading'
import type { LibraryContext } from './LibraryPage'

/**
 * "Add photos" of an album (`/albums/:albumId/add`): the library's timeline in selection mode, where a tap or Space
 * selects, and the selection bar's Add puts the chosen photos in the album and goes back to it. A page rather than a
 * dialog, so the windowed grid scrolls with the window as everywhere else; Back (or the back link) cancels.
 * `/shared/:albumId/add` (`shared`) is the same for a contributor to someone else's album: they add from their own
 * library, and the photos stay theirs.
 */
export function AlbumAddPage({ store, query, setToast, onClearSearch, onAddPhotos, shared = false }: LibraryContext & { shared?: boolean }) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const search = useQuerySearch()
  const { albumId = '' } = useParams()
  const [busy, setBusy] = useState(false)
  const listQuery = useMemo<LibraryQuery>(() => ({ view: 'photos', album: null, query }), [query])
  useEffect(() => store.open(listQuery), [store, listQuery])
  const list = store.list(listQuery)
  const order = useMemo(() => list.photos.map((p) => p.id), [list.photos])
  const selection = useSelection(order, `add\u0000${albumId}\u0000${query}`)
  useSelectionShortcuts(selection, list.photos.length > 0)

  const info = store.album(albumId)
  if (!store.canEditAlbums || info?.role === 'viewer') return <NotFound />
  const name = store.albumName(albumId)
  const back = { pathname: `/${shared ? 'shared' : 'albums'}/${encodeURIComponent(albumId)}`, search }

  async function add() {
    if (busy || selection.count === 0) return
    setBusy(true)
    const ids = selection.ids
    try {
      const album = await store.addToAlbum({ albumId }, ids)
      setToast(t('albums.added', { count: ids.length, name: album.name || name || '' }))
      void navigate(back)
    } catch {
      // The store showed a notice; the selection stays for another try.
      setBusy(false)
    }
  }

  return (
    <section className="content album-page-picker">
      <div className="section-heading">
        <div>
          <Link className="back-link" to={back}>
            {t('albums.backToAlbum')}
          </Link>
          <p className="eyebrow">{t('albums.addPhotos')}</p>
          <h1>{name === null ? t('albums.addPhotos') : t('albums.addTo', { name })}</h1>
        </div>
        <p>{t('albums.pickHint')}</p>
      </div>
      <SelectionBar
        count={selection.count}
        onClear={selection.clear}
        actions={[{ id: 'add', label: busy ? t('albums.adding') : t('albums.addSelected', { count: selection.count }), busy, icon: 'plus', primary: true, onSelect: () => void add() }]}
      />
      <SelectAllConfirm selection={selection} />
      {list.photos.length > 0 ? (
        <PhotoGrid
          photos={list.photos}
          label={t('albums.pickLabel')}
          selection={selection}
          selecting
          onOpen={(p) => selection.toggle(p.id)}
          paging={{ hasMore: list.hasMore, onLoadMore: () => store.loadMore(listQuery) }}
        />
      ) : list.error ? (
        <LoadFailed message={t('library.loadFailed')} onRetry={() => store.open(listQuery)} />
      ) : list.loading ? (
        <Loading shape="grid" label={t('library.loading')} />
      ) : (
        <EmptyState query={query} onClearSearch={onClearSearch} onAddPhotos={onAddPhotos} />
      )}
    </section>
  )
}
