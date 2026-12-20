import { useMemo, useState } from 'react'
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

const headings: Record<View, string> = { photos: 'Photos', favorites: 'Favorites', albums: 'Albums' }
const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`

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
    setToast('Moved out of your library')
  }

  async function share(p: Photo) {
    try {
      const outcome = await sharePhoto(p)
      if (outcome === 'downloaded') setToast(`Saved ${p.name} to your downloads`)
    } catch {
      setToast('Couldn’t share this photo')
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
              ← All albums
            </Link>
          )}
          <p className="eyebrow">Your private library</p>
          <h1>{album ?? headings[view]}</h1>
        </div>
        <p>{albumList ? plural(albums.length, 'album', 'albums') : plural(visible.length, 'photo', 'photos')}</p>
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
