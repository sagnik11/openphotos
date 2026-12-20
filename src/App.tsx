import { useMemo, useRef, useState } from 'react'
import './App.css'
import { AlbumRow } from './components/AlbumRow'
import { EmptyState } from './components/EmptyState'
import { PhotoGrid } from './components/PhotoGrid'
import { SelectionBar } from './components/SelectionBar'
import { Sidebar } from './components/Sidebar'
import { SaveError, Toast } from './components/Toast'
import { TopBar } from './components/TopBar'
import { Viewer } from './components/Viewer'
import { useSearchShortcut } from './hooks/useSearchShortcut'
import { useToast } from './hooks/useToast'
import { sharePhoto } from './share/sharePhoto'
import { useLibrary } from './store/library'
import { visiblePhotos } from './store/visible'
import type { Photo, View } from './types'
import { useImport } from './upload/useImport'

const headings: Record<View, string> = {
  photos: 'Photos',
  favorites: 'Favorites',
  albums: 'Albums',
}
const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`

export default function App() {
  const { photos, saveError, addPhotos, toggleFavorite, removePhotos } = useLibrary()
  const [view, setView] = useState<View>('photos')
  const [album, setAlbum] = useState<string | null>(null)
  const [query, setQuery] = useState('')
  const [selected, setSelected] = useState<string[]>([])
  const [activeId, setActiveId] = useState<string | null>(null)
  const [toast, setToast] = useToast()
  const inputRef = useRef<HTMLInputElement>(null)
  const searchRef = useRef<HTMLInputElement>(null)
  useSearchShortcut(searchRef)
  const importFiles = useImport(addPhotos, setToast)

  // The Albums view lists album cards; a photo grid only appears once an album is chosen.
  const albumList = view === 'albums' && album === null
  const visible = useMemo(() => visiblePhotos(photos, view, album, query), [photos, view, album, query])
  // The viewer shows whatever the library says about this id, so it can never go stale.
  // If the photo is removed, `active` becomes undefined and the viewer unmounts (closes).
  const active = useMemo(() => photos.find((p) => p.id === activeId), [photos, activeId])
  const activeIndex = active ? visible.findIndex((p) => p.id === active.id) : -1
  const prev = activeIndex > 0 ? visible[activeIndex - 1] : undefined
  const next = activeIndex >= 0 ? visible[activeIndex + 1] : undefined
  const albums = useMemo(() => [...new Set(photos.map((p) => p.album))], [photos])

  function remove(ids: string[]) {
    removePhotos(ids)
    setSelected([])
    setActiveId(null)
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
          setAlbum(null)
          setSelected([])
        }}
      />
      <main id="top">
        <TopBar query={query} inputRef={inputRef} searchRef={searchRef} onQueryChange={setQuery} onFiles={importFiles} />
        <section className="content">
          {saveError && <SaveError message={saveError} />}
          <div className="section-heading">
            <div>
              {album !== null && (
                <button className="back-link" onClick={() => { setAlbum(null); setSelected([]) }}>
                  ← All albums
                </button>
              )}
              <p className="eyebrow">Your private library</p>
              <h1>{view === 'albums' && album !== null ? album : headings[view]}</h1>
            </div>
            <p>{albumList ? plural(albums.length, 'album', 'albums') : plural(visible.length, 'photo', 'photos')}</p>
          </div>
          {albumList && (
            <AlbumRow albums={albums} photos={photos} onOpenAlbum={(a) => { setAlbum(a); setSelected([]) }} />
          )}
          {selected.length > 0 && (
            <SelectionBar count={selected.length} onRemove={() => remove(selected)} onClear={() => setSelected([])} />
          )}
          {albumList ? null : visible.length ? (
            <PhotoGrid
              photos={visible}
              selected={selected}
              onOpen={(p) => setActiveId(p.id)}
              onToggleSelect={toggleSelect}
              onToggleFavorite={toggleFavorite}
            />
          ) : (
            <EmptyState query={query} onClearSearch={() => setQuery('')} onAddPhotos={() => inputRef.current?.click()} />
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
