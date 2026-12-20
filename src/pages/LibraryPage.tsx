import { useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Link, useParams } from 'react-router'
import { AlbumRow } from '../components/AlbumRow'
import { EmptyState } from '../components/EmptyState'
import { PhotoGrid } from '../components/PhotoGrid'
import { SelectionBar } from '../components/SelectionBar'
import { SaveError } from '../components/Toast'
import { Viewer } from '../components/Viewer'
import { useQuerySearch } from '../hooks/useQuerySearch'
import { useViewerParam } from '../hooks/useViewerParam'
import { sharePhoto } from '../share/sharePhoto'
import { visiblePhotos } from '../store/visible'
import type { Photo, View } from '../types'

export type LibraryContext = {
  photos: Photo[]
  query: string
  saveError: string | null
  toggleFavorite: (id: string) => void
  removePhotos: (ids: string[]) => void
  setToast: (message: string) => void
  onAddPhotos: () => void
  onClearSearch: () => void
}

type Props = LibraryContext & { view: View }

export function LibraryPage({ view, photos, query, saveError, ...actions }: Props) {
  const { toggleFavorite, removePhotos, setToast } = actions
  const { t } = useTranslation()
  const { albumId } = useParams()
  const album = view === 'albums' && albumId !== undefined ? albumId : null
  const search = useQuerySearch()
  const viewer = useViewerParam()
  const [selected, setSelected] = useState<string[]>([])

  // The Albums view lists album cards; a photo grid only appears once an album is chosen.
  const albumList = view === 'albums' && album === null
  const visible = useMemo(() => visiblePhotos(photos, view, album, query), [photos, view, album, query])
  // The viewer shows whatever the library says about this id, so it can never go stale.
  // If the photo is removed (or the id is unknown), `active` is undefined and no viewer shows.
  const active = photos.find((p) => p.id === viewer.openId)
  const activeIndex = active ? visible.findIndex((p) => p.id === active.id) : -1
  const prev = activeIndex > 0 ? visible[activeIndex - 1] : undefined
  const next = activeIndex >= 0 ? visible[activeIndex + 1] : undefined
  const albums = useMemo(() => [...new Set(photos.map((p) => p.album))], [photos])

  function remove(ids: string[]) {
    removePhotos(ids)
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

  return (
    <section className="content">
      {saveError && <SaveError message={saveError} />}
      <div className="section-heading">
        <div>
          {album !== null && (
            <Link className="back-link" to={{ pathname: '/albums', search }}>
              {t('library.backToAlbums')}
            </Link>
          )}
          <p className="eyebrow">{t('library.eyebrow')}</p>
          <h1>{album ?? t(`nav.${view}`)}</h1>
        </div>
        <p>
          {albumList
            ? t('library.albumCount', { count: albums.length })
            : t('library.photoCount', { count: visible.length })}
        </p>
      </div>
      {albumList && <AlbumRow albums={albums} photos={photos} />}
      {selected.length > 0 && (
        <SelectionBar count={selected.length} onRemove={() => remove(selected)} onClear={() => setSelected([])} />
      )}
      {albumList ? null : visible.length ? (
        <PhotoGrid
          photos={visible}
          selected={selected}
          onOpen={(p) => viewer.open(p.id)}
          onToggleSelect={toggleSelect}
          onToggleFavorite={toggleFavorite}
        />
      ) : (
        <EmptyState query={query} onClearSearch={actions.onClearSearch} onAddPhotos={actions.onAddPhotos} />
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
          onFavorite={toggleFavorite}
          onShare={share}
          onRemove={remove}
        />
      )}
    </section>
  )
}
