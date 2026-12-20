import { useEffect, useMemo, useRef, useState } from 'react'
import './App.css'
import { AlbumRow } from './components/AlbumRow'
import { EmptyState } from './components/EmptyState'
import { PhotoGrid } from './components/PhotoGrid'
import { SelectionBar } from './components/SelectionBar'
import { Sidebar } from './components/Sidebar'
import { Toast } from './components/Toast'
import { TopBar } from './components/TopBar'
import { Viewer } from './components/Viewer'
import { useLibrary } from './store/library'
import type { Photo, View } from './types'
import { addFiles } from './upload/addFiles'

const headings: Record<View, string> = {
  photos: 'Photos',
  favorites: 'Favorites',
  albums: 'Albums',
}

export default function App() {
  const { photos, addPhoto, toggleFavorite, removePhotos } = useLibrary()
  const [view, setView] = useState<View>('photos')
  const [query, setQuery] = useState('')
  const [selected, setSelected] = useState<string[]>([])
  const [activeId, setActiveId] = useState<string | null>(null)
  const [toast, setToast] = useState('')
  const inputRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    if (!toast) return
    const t = setTimeout(() => setToast(''), 2600)
    return () => clearTimeout(t)
  }, [toast])

  const visible = useMemo(
    () =>
      photos.filter(
        (p) =>
          (view === 'photos' || (view === 'favorites' && p.favorite) || view === 'albums') &&
          `${p.name} ${p.album}`.toLowerCase().includes(query.toLowerCase()),
      ),
    [photos, query, view],
  )
  // The viewer shows whatever the library says about this id, so it can never go stale.
  // If the photo is removed, `active` becomes undefined and the viewer unmounts (closes).
  const active = useMemo(() => photos.find((p) => p.id === activeId), [photos, activeId])
  const activeIndex = active ? visible.findIndex((p) => p.id === active.id) : -1
  const prev = activeIndex > 0 ? visible[activeIndex - 1] : undefined
  const next = activeIndex >= 0 ? visible[activeIndex + 1] : undefined
  const albums = useMemo(() => [...new Set(photos.map((p) => p.album))], [photos])

  function importFiles(files: FileList | null) {
    const count = addFiles(files, addPhoto)
    if (!count) return
    setToast(`${count} ${count === 1 ? 'photo' : 'photos'} added`)
  }

  function remove(ids: string[]) {
    removePhotos(ids)
    setSelected([])
    setActiveId(null)
    setToast('Moved out of your library')
  }

  async function share(p: Photo) {
    if (navigator.share) {
      await navigator.share({
        title: p.name,
        text: `A photo from OpenPhotos: ${p.name}`,
        url: p.url,
      })
    } else {
      await navigator.clipboard.writeText(p.url)
      setToast('Photo link copied')
    }
  }

  function toggleSelect(id: string) {
    setSelected((s) => (s.includes(id) ? s.filter((x) => x !== id) : [...s, id]))
  }

  return (
    <div className="app-shell">
      <Sidebar
        view={view}
        photos={photos}
        onSelectView={(next) => {
          setView(next)
          setSelected([])
        }}
      />
      <main id="top">
        <TopBar
          query={query}
          inputRef={inputRef}
          onQueryChange={setQuery}
          onFiles={importFiles}
        />
        <section className="content">
          <div className="section-heading">
            <div>
              <p className="eyebrow">Your private library</p>
              <h1>{headings[view]}</h1>
            </div>
            <p>
              {visible.length} {visible.length === 1 ? 'memory' : 'memories'}
            </p>
          </div>
          {view === 'albums' && (
            <AlbumRow
              albums={albums}
              photos={photos}
              onOpenAlbum={(album) => {
                setView('photos')
                setQuery(album)
              }}
            />
          )}
          {selected.length > 0 && (
            <SelectionBar
              count={selected.length}
              onRemove={() => remove(selected)}
              onClear={() => setSelected([])}
            />
          )}
          {visible.length ? (
            <PhotoGrid
              photos={visible}
              selected={selected}
              onOpen={(p) => setActiveId(p.id)}
              onToggleSelect={toggleSelect}
              onToggleFavorite={toggleFavorite}
            />
          ) : (
            <EmptyState
              query={query}
              onClearSearch={() => setQuery('')}
              onAddPhotos={() => inputRef.current?.click()}
            />
          )}
        </section>
      </main>
      {active && (
        <Viewer
          photo={active}
          hasPrev={!!prev}
          hasNext={!!next}
          onPrev={() => prev && setActiveId(prev.id)}
          onNext={() => next && setActiveId(next.id)}
          onFirst={() => visible[0] && setActiveId(visible[0].id)}
          onLast={() => visible.length > 0 && setActiveId(visible[visible.length - 1].id)}
          onClose={() => setActiveId(null)}
          onFavorite={toggleFavorite}
          onShare={share}
          onRemove={remove}
        />
      )}
      {toast && <Toast message={toast} />}
    </div>
  )
}
