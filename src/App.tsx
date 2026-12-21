import { useRef } from 'react'
import { Navigate, Route, Routes, useSearchParams } from 'react-router'
import { RouteBoundary } from './components/ErrorBoundary'
import { NotFound } from './components/NotFound'
import { Sidebar } from './components/Sidebar'
import { TabBar } from './components/TabBar'
import { Toast } from './components/Toast'
import { TopBar } from './components/TopBar'
import { UploadDropZone } from './components/UploadDropZone'
import { UploadAnnouncer, UploadPanel } from './components/UploadPanel'
import { useSearchShortcut } from './hooks/useSearchShortcut'
import { useToast } from './hooks/useToast'
import { LibraryPage, type LibraryContext } from './pages/LibraryPage'
import { useLibrary } from './store/library'
import type { View } from './types'
import { useImport } from './upload/useImport'
import { useKeepTabOpen, useServerAvailable, useUploads } from './upload/useUploads'

export default function App() {
  const { photos, saveError, addPhotos, toggleFavorite, removePhotos } = useLibrary()
  const [params, setParams] = useSearchParams()
  const [toast, setToast] = useToast()
  const inputRef = useRef<HTMLInputElement>(null)
  const searchRef = useRef<HTMLInputElement>(null)
  useSearchShortcut(searchRef)
  const importFiles = useImport(addPhotos, setToast)
  // With an OpenPhotos server behind this page, files go to the upload queue; otherwise they stay in the
  // browser-only library as before (see README, "Uploading").
  const serverUploads = useServerAvailable()
  const uploads = useUploads(serverUploads)
  useKeepTabOpen(uploads.snapshot.summary.busy)

  // The search text is URL state (`q`), replaced rather than pushed so typing leaves no history.
  const query = params.get('q') ?? ''
  const setQuery = (q: string) =>
    setParams(
      (p) => {
        const next = new URLSearchParams(p)
        if (q) next.set('q', q)
        else next.delete('q')
        return next
      },
      { replace: true },
    )

  const ctx: LibraryContext = {
    photos,
    query,
    saveError,
    toggleFavorite,
    removePhotos,
    setToast,
    onAddPhotos: () => inputRef.current?.click(),
    onClearSearch: () => setQuery(''),
  }
  const page = (view: View) => (
    <RouteBoundary>
      <LibraryPage view={view} {...ctx} />
    </RouteBoundary>
  )

  return (
    <div className="app-shell">
      <Sidebar photos={photos} />
      <main id="top">
        <TopBar
          query={query}
          inputRef={inputRef}
          searchRef={searchRef}
          onQueryChange={setQuery}
          onFiles={importFiles}
          uploads={serverUploads ? { onInputs: uploads.addFiles } : undefined}
        />
        <Routes>
          <Route path="/" element={page('photos')} />
          <Route path="/photos" element={<Navigate to={{ pathname: '/', search: params.toString() }} replace />} />
          <Route path="/favorites" element={page('favorites')} />
          <Route path="/albums" element={page('albums')} />
          <Route path="/albums/:albumId" element={page('albums')} />
          <Route
            path="*"
            element={
              <RouteBoundary>
                <NotFound />
              </RouteBoundary>
            }
          />
        </Routes>
      </main>
      <TabBar />
      {toast && <Toast message={toast} />}
      {uploads.engine && uploads.actions && (
        <>
          <UploadDropZone onInputs={uploads.addFiles} />
          <UploadAnnouncer snapshot={uploads.snapshot} notice={uploads.notice} />
          <UploadPanel
            snapshot={uploads.snapshot}
            notice={uploads.notice}
            actions={uploads.actions}
            onDismissNotice={uploads.dismissNotice}
            onSelectFiles={() => inputRef.current?.click()}
          />
        </>
      )}
    </div>
  )
}
