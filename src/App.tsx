import { lazy, Suspense, useRef } from 'react'
import { Navigate, Route, Routes, useLocation, useSearchParams } from 'react-router'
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
import { AuthGate } from './auth/AuthGate'
import { isPublicAuthPath, isSetupPath } from './auth/guard'
import { AuthProvider } from './auth/AuthProvider'
import { useAuth, type Bootstrap } from './auth/session'
import { Splash } from './pages/auth/StatusPages'
import { useLibrary } from './store/library'
import type { View } from './types'
import { useImport } from './upload/useImport'
import { useKeepTabOpen, useUploads } from './upload/useUploads'

// Account, admin and auth screens (and the Better Auth client they use) load on demand, so local mode downloads none of it.
const SignInPage = lazy(() => import('./pages/auth/SignInPage').then((m) => ({ default: m.SignInPage })))
const SetupWizard = lazy(() => import('./pages/auth/SetupWizard').then((m) => ({ default: m.SetupWizard })))
const InvitePage = lazy(() => import('./pages/auth/LinkPages').then((m) => ({ default: m.InvitePage })))
const ResetPage = lazy(() => import('./pages/auth/LinkPages').then((m) => ({ default: m.ResetPage })))
const AccountPage = lazy(() => import('./pages/account/AccountPage').then((m) => ({ default: m.AccountPage })))
const UsersPage = lazy(() => import('./pages/admin/UsersPage').then((m) => ({ default: m.UsersPage })))
const StoragePage = lazy(() => import('./pages/admin/StoragePage').then((m) => ({ default: m.StoragePage })))

/** Screens outside the app shell: sign-in, the setup wizard and the invite and reset pages. */
function AuthRoutes() {
  return (
    <Suspense fallback={<Splash />}>
    <Routes>
      <Route path="/sign-in" element={<SignInPage />} />
      <Route path="/setup/*" element={<SetupWizard />} />
      <Route path="/invite" element={<InvitePage />} />
      <Route path="/invite/:token" element={<InvitePage />} />
      <Route path="/reset" element={<ResetPage />} />
      <Route path="/reset/:token" element={<ResetPage />} />
    </Routes>
    </Suspense>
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
      <Suspense fallback={null}>{children}</Suspense>
    </RouteBoundary>
  )
}

/** `bootstrap` replaces the server calls of the session bootstrap (tests). */
export default function App({ bootstrap }: { bootstrap?: Bootstrap }) {
  return (
    <AuthProvider deps={bootstrap}>
      <AuthedApp />
    </AuthProvider>
  )
}

function AuthedApp() {
  const { pathname } = useLocation()
  return <AuthGate>{isPublicAuthPath(pathname) || isSetupPath(pathname) ? <AuthRoutes /> : <Shell />}</AuthGate>
}

function Shell() {
  const { photos, saveError, addPhotos, toggleFavorite, removePhotos } = useLibrary()
  const [params, setParams] = useSearchParams()
  const [toast, setToast] = useToast()
  const inputRef = useRef<HTMLInputElement>(null)
  const searchRef = useRef<HTMLInputElement>(null)
  useSearchShortcut(searchRef)
  const importFiles = useImport(addPhotos, setToast)
  // With an OpenPhotos server behind this page, files go to the upload queue; otherwise they stay in the
  // browser-only library as before (see README, "Uploading").
  const { state: auth } = useAuth()
  const serverUploads = auth.status === 'signed-in' && auth.keys === 'ready'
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
          <Route path="/account" element={<Guarded><AccountPage /></Guarded>} />
          <Route path="/admin/users" element={<Guarded roles={['owner', 'admin']}><UsersPage /></Guarded>} />
          <Route path="/admin/storage" element={<Guarded roles={['owner']}><StoragePage /></Guarded>} />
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
