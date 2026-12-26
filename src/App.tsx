import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react'
import { useTranslation } from 'react-i18next'
import { Navigate, Route, Routes, useLocation, useNavigate, useSearchParams } from 'react-router'
import { RouteBoundary } from './components/ErrorBoundary'
import { NotFound } from './components/NotFound'
import { OfflineNotice } from './components/OfflineNotice'
import { Sidebar } from './components/Sidebar'
import { TabBar } from './components/TabBar'
import { Toast } from './components/Toast'
import { TopBar } from './components/TopBar'
import { UploadDropZone } from './components/UploadDropZone'
import { UploadAnnouncer, UploadPanel } from './components/UploadPanel'
import { Loading } from './ui/Loading'
import { PageShortcuts } from './keys/PageShortcuts'
import { useToast } from './hooks/useToast'
import { AlbumAddPage } from './pages/AlbumAddPage'
import { TrashPage } from './pages/TrashPage'
import { UsageProvider } from './storage/UsageProvider'
import { LibraryPage, type LibraryContext } from './pages/LibraryPage'
import { SharedPage } from './pages/SharedPage'
import { CONNECT_PATH } from './agents/api'
import { AuthGate } from './auth/AuthGate'
import { isPublicAuthPath, isSetupPath } from './auth/guard'
import { AuthProvider } from './auth/AuthProvider'
import { useAuth, type Bootstrap } from './auth/session'
import { Splash } from './pages/auth/StatusPages'
import { MigrationPrompt } from './migrate/MigrationPrompt'
import { LateMl } from './ml/LateMl'
import { searchWorks, textWorks, useMl } from './ml/state'
import { parseFilters, writeFilters } from './filters/model'
import type { Chosen } from './search/understand'
import { createLibraryApi } from './store/api'
import { useLibraryStore } from './store/useLibrary'
import type { Photo, View } from './types'
import { useImport } from './upload/useImport'
import { useStorageGate } from './upload/useStorageGate'
import { useProcessing } from './upload/useProcessing'
import { transferActivity } from './export/activity'
import { useKeepTabOpen, useUploads } from './upload/useUploads'
import { useAlbumAdds } from './upload/useAlbumAdds'
import type { AlbumUploads } from './components/AlbumUpload'
import type { UploadInput } from './upload/engine'

// Account, admin and auth screens (and the Better Auth client they use) load on demand, so local mode downloads none of it.
const SignInPage = lazy(() => import('./pages/auth/SignInPage').then((m) => ({ default: m.SignInPage })))
const ForgotPage = lazy(() => import('./pages/auth/ForgotPage').then((m) => ({ default: m.ForgotPage })))
const SetupWizard = lazy(() => import('./pages/auth/SetupWizard').then((m) => ({ default: m.SetupWizard })))
const InvitePage = lazy(() => import('./pages/auth/LinkPages').then((m) => ({ default: m.InvitePage })))
const ResetPage = lazy(() => import('./pages/auth/LinkPages').then((m) => ({ default: m.ResetPage })))
const AccountPage = lazy(() => import('./pages/account/AccountPage').then((m) => ({ default: m.AccountPage })))
const ExportPage = lazy(() => import('./export/ExportPage').then((m) => ({ default: m.ExportPage })))
const ImportPage = lazy(() => import('./import/ImportPage').then((m) => ({ default: m.ImportPage })))
const UsersPage = lazy(() => import('./pages/admin/UsersPage').then((m) => ({ default: m.UsersPage })))
const KeysPage = lazy(() => import('./pages/admin/KeysPage').then((m) => ({ default: m.KeysPage })))
const StoragePage = lazy(() => import('./pages/admin/StoragePage').then((m) => ({ default: m.StoragePage })))
const DuplicatesPage = lazy(() => import('./duplicates/DuplicatesPage').then((m) => ({ default: m.DuplicatesPage })))
// The map (OP-045) and MapLibre load only on the map routes.
const MapPage = lazy(() => import('./map/MapPage').then((m) => ({ default: m.MapPage })))
// Places (OP-046); their small maps load MapLibre on their own, when there is something to draw.
const PlacesPage = lazy(() => import('./places/PlacesPage').then((m) => ({ default: m.PlacesPage })))
const PlacePage = lazy(() => import('./places/PlacePage').then((m) => ({ default: m.PlacePage })))
// People; their words and styles come with them.
const PeoplePage = lazy(() => import('./people/PeoplePage').then((m) => ({ default: m.PeoplePage })))
const PersonPage = lazy(() => import('./people/PersonPage').then((m) => ({ default: m.PersonPage })))
const FacesPage = lazy(() => import('./people/FacesPage').then((m) => ({ default: m.FacesPage })))
const SuggestedPage = lazy(() => import('./tags/SuggestedPage').then((m) => ({ default: m.SuggestedPage })))
const TagsPage = lazy(() => import('./tags/TagsPage').then((m) => ({ default: m.TagsPage })))
// Connected apps: the question an app such as Claude brings along.
const ConnectPage = lazy(() => import('./agents/ConnectPage').then((m) => ({ default: m.ConnectPage })))
const SmartAlbumPage = lazy(() => import('./smart/SmartAlbumPage').then((m) => ({ default: m.SmartAlbumPage })))

/** Screens outside the app shell: sign-in, a forgotten password, the setup wizard and the invite and reset pages. */
function AuthRoutes() {
  return (
    <Suspense fallback={<Splash />}>
    {/* The address of these pages can hold a token: nothing of it goes to another site, not even the origin. */}
    <meta name="referrer" content="same-origin" />
    <Routes>
      <Route path="/sign-in" element={<SignInPage />} />
      <Route path="/forgot-password" element={<ForgotPage />} />
      <Route path="/setup/*" element={<SetupWizard />} />
      <Route path="/invite" element={<InvitePage />} />
      <Route path="/invite/:token" element={<InvitePage />} />
      <Route path="/reset" element={<ResetPage />} />
      <Route path="/reset/:token" element={<ResetPage />} />
    </Routes>
    </Suspense>
  )
}

/** While a page's code is on its way. */
function PageLoading() {
  const { t } = useTranslation()
  return (
    <section className="content">
      <Loading shape="page" label={t('loading.page')} />
    </section>
  )
}

/** Account and admin pages exist only with a server; owners (and for users, admins) may open the admin ones. */
function Guarded({ roles, children }: { roles?: string[]; children: React.ReactNode }) {
  const { state } = useAuth()
  if (state.status !== 'signed-in' || (roles && !roles.includes(state.user.role))) {
    return (
      <RouteBoundary>
        <NotFound />
      </RouteBoundary>
    )
  }
  return (
    <RouteBoundary>
      <Suspense fallback={<PageLoading />}>{children}</Suspense>
    </RouteBoundary>
  )
}

/** `bootstrap` replaces the server calls of the session bootstrap (tests). */
export default function App({ bootstrap }: { bootstrap?: Bootstrap }) {
  return (
    <AuthProvider deps={bootstrap}>
      <AuthedApp />
      <OfflineNotice />
    </AuthProvider>
  )
}

function AuthedApp() {
  const { pathname } = useLocation()
  const { state } = useAuth()
  if (pathname === CONNECT_PATH && state.status === 'signed-in') {
    return (
      <AuthGate>
        <Suspense fallback={<Splash />}>
          <ConnectPage />
        </Suspense>
      </AuthGate>
    )
  }
  return <AuthGate>{isPublicAuthPath(pathname) || isSetupPath(pathname) ? <AuthRoutes /> : <Shell />}</AuthGate>
}

const noSubscribe = () => () => {}

/** The pages with a list the search text applies to. From the others, Enter goes to Photos. */
const SEARCHED = /^\/($|favorites|map|places\/.|(albums|shared|people)\/.)/

function Shell() {
  const { t } = useTranslation()
  const [params, setParams] = useSearchParams()
  const [toast, setToast, dismissToast] = useToast()
  const inputRef = useRef<HTMLInputElement>(null)
  const searchRef = useRef<HTMLInputElement>(null)
  // With an OpenPhotos server behind this page and someone signed in, the library and the upload queue are the
  // server's; otherwise everything stays in the browser-only library as in 0.1.0 (see README, "Uploading").
  const { state: auth } = useAuth()
  const serverUploads = auth.status === 'signed-in' && auth.keys === 'ready'
  const { store, version } = useLibraryStore(serverUploads && auth.status === 'signed-in' ? auth.user.id : null)
  const addPhotos = useCallback((photos: Photo[]) => store.addPhotos(photos), [store])
  const importFiles = useImport(addPhotos, setToast)
  const uploads = useUploads(serverUploads)
  const processing = useProcessing(store, version, uploads.snapshot)
  const storage = useStorageGate(store, uploads.engine, uploads.snapshot)
  const albumAdds = useAlbumAdds(uploads.engine, store, auth.status === 'signed-in' ? auth.user.id : null, (albumId, reason, count) =>
    setToast(reason === 'gone' ? t('albumUpload.gone', { count }) : t('albumUpload.readOnly', { count, name: store.albumName(albumId) ?? '' })),
  )
  // Adds still waiting to go into an album keep the tab-close warning up too.
  const addsWaiting = useSyncExternalStore(albumAdds ? albumAdds.subscribe : noSubscribe, () => albumAdds?.pendingTotal() ?? 0)
  const transferring = useSyncExternalStore(transferActivity.subscribe, transferActivity.get)
  useKeepTabOpen(uploads.snapshot.summary.busy || addsWaiting > 0 || transferring)
  // An album page that takes uploads sets itself as the target of files dropped on the window.
  const [dropTarget, setDropTarget] = useState<{ id: string; name: string } | null>(null)
  const { addFiles } = uploads
  const dropInto = useCallback(
    (inputs: UploadInput[]) => addFiles(inputs, dropTarget?.id ?? null),
    [addFiles, dropTarget],
  )
  const albumUploads: AlbumUploads | undefined = uploads.engine
    ? { add: (inputs, albumId) => addFiles(inputs, albumId), setDropTarget, snapshot: uploads.snapshot, adds: albumAdds }
    : undefined

  // A finished upload shows up in the grid at once (the live stream would bring it too, a moment later).
  const finished = uploads.snapshot.summary.done + uploads.snapshot.summary.duplicate
  const lastFinished = useRef(finished)
  useEffect(() => {
    if (finished > lastFinished.current) void store.sync()
    lastFinished.current = finished
  }, [finished, store])

  const migrationDeps = useMemo(
    () => (uploads.engine ? { engine: uploads.engine, api: createLibraryApi() } : null),
    [uploads.engine],
  )

  // Counts what makes a search that is still waiting for names out of date.
  const searches = useRef(0)
  const [waiting, setWaiting] = useState(false)
  const [applied, setApplied] = useState(0)
  // The search text is URL state (`q`), replaced rather than pushed so typing leaves no history.
  const query = params.get('q') ?? ''
  const setQuery = (q: string) => {
    searches.current++
    setWaiting(false)
    setParams(
      (p) => {
        const next = new URLSearchParams(p)
        if (q) next.set('q', q)
        else next.delete('q')
        // Text takes the place of the photo that others were compared with.
        next.delete('like')
        return next
      },
      { replace: true },
    )
  }

  // Enter in the search box: the text as it was then.
  const [entered, setEntered] = useState<string | null>(null)
  const ml = useMl()
  const describes = searchWorks(ml)
  const asks = describes || textWorks(ml)
  const { pathname } = useLocation()
  const navigate = useNavigate()
  const elsewhere = !SEARCHED.test(pathname)
  // Names and dates in the text become filters on Enter (`src/search`), where it searches photos.
  const understands = store.mode === 'server' && (asks || !elsewhere)
  const now = useRef({ params, pathname })
  useEffect(() => {
    if (now.current.pathname !== pathname) {
      searches.current++
      setWaiting(false)
    }
    now.current = { params, pathname }
  }, [params, pathname])
  const search = (text: string, chosen?: Chosen) => {
    const mine = ++searches.current
    const plain = () => {
      setEntered(text)
      if (asks && text.trim() && elsewhere) void navigate({ pathname: '/', search: `?${new URLSearchParams({ q: text })}` })
    }
    if (!understands || !text.trim()) return plain()
    setWaiting(true)
    void import('./search/understand')
      .then((m) => m.understand(text, pathname, chosen))
      .catch(() => null)
      .then((found) => {
        if (mine !== searches.current) return
        setWaiting(false)
        if (!found) return plain()
        const next = elsewhere ? new URLSearchParams() : new URLSearchParams(now.current.params)
        next.delete('like')
        found.keep()
        setApplied((n) => n + 1)
        setEntered(found.rest)
        void navigate({ pathname: found.favorites ? '/favorites' : elsewhere ? '/' : pathname, search: writeFilters(next, found.apply(parseFilters(next).state)).toString() })
      })
  }

  const ctx: LibraryContext = {
    store,
    version,
    query,
    entered: entered === query,
    setToast,
    banner:
      store.mode === 'server' && migrationDeps ? (
        <MigrationPrompt deps={migrationDeps} onFinished={() => void store.sync()} />
      ) : undefined,
    onAddPhotos: () => inputRef.current?.click(),
    onClearSearch: () => setQuery(''),
    albumUploads,
    storage: storage.problem,
  }
  const mapPage = (view: 'photos' | 'albums' | 'shared') => (
    <RouteBoundary>
      <Suspense fallback={<PageLoading />}>
        <MapPage view={view} {...ctx} />
      </Suspense>
    </RouteBoundary>
  )
  const lazyPage = (children: React.ReactNode) => (
    <RouteBoundary>
      <Suspense fallback={<PageLoading />}>{children}</Suspense>
    </RouteBoundary>
  )
  const page = (view: View) => (
    <RouteBoundary>
      <LibraryPage view={view} {...ctx} />
    </RouteBoundary>
  )

  return (
    <UsageProvider store={store}>
    <div className="app-shell">
      <PageShortcuts server={store.mode === 'server'} toast={toast} dismissToast={dismissToast} />
      <Sidebar
        counts={store.metaState() === 'ready' ? store.counts() : null}
        mode={store.mode}
        shared={store.canShare}
        albums={
          store.canEditAlbums
            ? [
                ...store.albums().map((a) => ({ id: a.id, name: a.name, to: `/albums/${encodeURIComponent(a.id)}` })),
                ...store
                  .sharedAlbums()
                  .albums.filter((a) => a.role === 'contributor')
                  .map((a) => ({ id: a.id, name: a.name, to: `/shared/${encodeURIComponent(a.id)}` })),
              ]
            : []
        }
        onDropPhotos={(albumId, drag) => {
          const foreign = new Set(drag.foreign)
          const own = drag.ids.filter((id) => !foreign.has(id))
          if (!own.length) return setToast(t('albums.dropOnlyOwn'))
          // A failure shows the store's notice.
          void store.addToAlbum({ albumId }, own).then(
            (album) => setToast(t('albums.added', { count: own.length, name: album.name })),
            () => {},
          )
        }}
      />
      <main id="top">
        <TopBar
          query={query}
          inputRef={inputRef}
          searchRef={searchRef}
          onQueryChange={setQuery}
          onSearch={search}
          help={understands ? { pathname, waiting, applied } : undefined}
          describes={describes}
          asks={asks}
          onFiles={importFiles}
          uploads={serverUploads ? { onInputs: uploads.addFiles } : undefined}
        />
        <Routes>
          <Route path="/" element={page('photos')} />
          <Route path="/photos" element={<Navigate to={{ pathname: '/', search: params.toString() }} replace />} />
          <Route path="/favorites" element={page('favorites')} />
          <Route path="/map" element={mapPage('photos')} />
          <Route path="/places" element={lazyPage(<PlacesPage {...ctx} />)} />
          <Route path="/places/:placeId" element={lazyPage(<PlacePage {...ctx} />)} />
          <Route path="/people" element={lazyPage(<PeoplePage setToast={setToast} />)} />
          <Route path="/people/:personId" element={lazyPage(<PersonPage {...ctx} />)} />
          <Route path="/people/:personId/faces" element={lazyPage(<FacesPage setToast={setToast} />)} />
          <Route path="/tags" element={store.mode === 'server' ? lazyPage(<TagsPage setToast={setToast} />) : <NotFound />} />
          <Route path="/tags/suggested/:word" element={store.mode === 'server' ? lazyPage(<SuggestedPage setToast={setToast} />) : <NotFound />} />
          <Route path="/albums" element={page('albums')} />
          <Route path="/albums/smart/:smartId" element={lazyPage(<SmartAlbumPage {...ctx} />)} />
          <Route path="/albums/:albumId" element={page('albums')} />
          <Route path="/albums/:albumId/map" element={mapPage('albums')} />
          <Route
            path="/albums/:albumId/add"
            element={
              <RouteBoundary>
                <AlbumAddPage {...ctx} />
              </RouteBoundary>
            }
          />
          <Route
            path="/trash"
            element={
              <RouteBoundary>
                <TrashPage {...ctx} />
              </RouteBoundary>
            }
          />
          <Route path="/duplicates" element={lazyPage(<DuplicatesPage {...ctx} />)} />
          <Route path="/shared" element={<RouteBoundary><SharedPage {...ctx} /></RouteBoundary>} />
          <Route path="/shared/:albumId" element={page('shared')} />
          <Route path="/shared/:albumId/map" element={mapPage('shared')} />
          <Route path="/shared/:albumId/add" element={<RouteBoundary><AlbumAddPage {...ctx} shared /></RouteBoundary>} />
          <Route path="/account" element={<Guarded><AccountPage uploading={uploads.snapshot.summary.busy} /></Guarded>} />
          <Route path="/export" element={<Guarded><ExportPage albumName={(id) => store.albumName(id)} /></Guarded>} />
          <Route path="/import" element={<Guarded><ImportPage engine={uploads.engine} /></Guarded>} />
          <Route path="/admin/users" element={<Guarded roles={['owner', 'admin']}><UsersPage /></Guarded>} />
          <Route path="/admin/keys" element={<Guarded roles={['owner']}><KeysPage /></Guarded>} />
          <Route path="/admin/storage" element={<Guarded roles={['owner']}><StoragePage onChanged={() => void storage.recheck()} /></Guarded>} />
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
      <TabBar shared={store.canShare} map={store.mode === 'server'} />
      {serverUploads && <LateMl />}
      {toast && <Toast message={toast.message} action={toast.action} onDismiss={dismissToast} />}
      {uploads.engine && uploads.actions && (
        <>
          <UploadDropZone onInputs={dropInto} albumName={dropTarget?.name ?? null} />
          <UploadAnnouncer snapshot={uploads.snapshot} notice={uploads.notice} left={uploads.left} processing={processing} />
          <UploadPanel
            snapshot={uploads.snapshot}
            notice={uploads.notice}
            left={uploads.left}
            library={store}
            actions={uploads.actions}
            onDismissNotice={uploads.dismissNotice}
            onSelectFiles={() => inputRef.current?.click()}
            processing={processing}
          />
        </>
      )}
    </div>
    </UsageProvider>
  )
}
