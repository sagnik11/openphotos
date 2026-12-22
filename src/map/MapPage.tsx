/**
 * The Map page (OP-045, 07 section 2): the library's geotagged photos on a map, clustered, with the photos in view as
 * a list beside it. `/map` is the whole library; `/albums/:albumId/map` and `/shared/:albumId/map` one album.
 *
 * What it loads, in order: the location counts (`POST /api/facets`) and the newest geotagged photos anywhere
 * (`points.ts`), which give the first view (the URL's `ll`/`z`, else the photos' bounds); then MapLibre (lazy, only
 * with WebGL), and on every pan or zoom, after a short pause, the photos of the new view unless the cache already
 * holds them all. Without WebGL, or when the map cannot load its style, the list stands alone.
 *
 * `?place=none` lists the photos without a location instead (the parameter 04 section 6 names for "No location").
 */
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { Link, useLocation, useParams, useSearchParams } from 'react-router'
import { Icon } from '../components/Icon'
import { NotFound } from '../components/NotFound'
import { Viewer } from '../components/Viewer'
import { useViewerParam } from '../hooks/useViewerParam'
import type { LibraryContext } from '../pages/LibraryPage'
import { sharePhoto } from '../share/sharePhoto'
import type { Photo } from '../types'
import { Button } from '../ui/Button'
import { boundsOfPoints, containsPoint, formatPosition, padBBox, parsePosition, WORLD, type BBox } from './geo'
import type { MapFailure, MapStart, Viewport } from './MapCanvas'
import { fetchCountIn, fetchLocationCounts, fetchPoints, fetchUnlocated, PointCache, type LocationCounts, type MapScope } from './points'
import { PhotoStrip } from './PhotoStrip'
import './map.css'

const loadCanvas = () => import('./MapCanvas')
const MapCanvas = lazy(loadCanvas)

/** A pause after the map stops moving before the photos of the new view are fetched. */
export const VIEWPORT_DEBOUNCE_MS = 300
/** A view's fetch covers this much more on every side, so a small pan needs none. */
const FETCH_PADDING = 0.25
/** The list beside the map shows at most this many photos; zooming in shows the rest. */
export const LIST_LIMIT = 120

function hasWebGL(): boolean {
  try {
    const canvas = document.createElement('canvas')
    return !!(canvas.getContext('webgl2') ?? canvas.getContext('webgl'))
  } catch {
    return false
  }
}

/** The style's language: the UI language's primary subtag when the server can take it, else English. */
function styleLang(language: string | undefined): string {
  const primary = (language ?? 'en').split('-')[0]!.toLowerCase()
  return /^[a-z]{2,3}$/.test(primary) ? primary : 'en'
}

type Props = LibraryContext & { view: 'photos' | 'albums' | 'shared' }

type Seed =
  | { status: 'loading' }
  | { status: 'error' }
  | { status: 'ready'; counts: LocationCounts; start: MapStart | null; complete: boolean }

export function MapPage(props: Props) {
  const [params] = useSearchParams()
  const { albumId } = useParams()
  if (props.store.mode !== 'server') return <NotFound />
  // Keyed by scope: another album or search starts the list over.
  if (params.get('place') === 'none') return <UnlocatedList key={`${albumId ?? ''}\u0000${params.get('q') ?? ''}`} {...props} />
  return <MapView {...props} />
}

function useScope(view: Props['view'], query: string): { scope: MapScope; albumId: string | null } {
  const { albumId } = useParams()
  const album = view !== 'photos' && albumId !== undefined ? albumId : null
  const scope = useMemo(() => ({ albumId: album, q: query }), [album, query])
  return { scope, albumId: album }
}

/** The page heading: "Map", or the album's name with a link back to it. */
function Heading({ view, albumId, title, aside }: { view: Props['view']; albumId: string | null; title: string; aside?: ReactNode }) {
  const { t } = useTranslation()
  const [params] = useSearchParams()
  const q = params.get('q')
  const search = q ? `?${new URLSearchParams({ q })}` : ''
  return (
    <div className="section-heading">
      <div>
        {albumId !== null && (
          <Link className="back-link" to={{ pathname: `/${view === 'shared' ? 'shared' : 'albums'}/${encodeURIComponent(albumId)}`, search }}>
            {t('map.backToAlbum')}
          </Link>
        )}
        <p className="eyebrow">{albumId !== null ? t('nav.map') : t('library.eyebrow')}</p>
        <h1>{title}</h1>
      </div>
      {aside}
    </div>
  )
}

/** The viewer over a list of photos: previous and next follow the list (the photos in view, or the loaded page). */
function ListViewer({ list, extra, store, setToast }: { list: readonly Photo[]; extra: (id: string) => Photo | undefined } & Pick<Props, 'store' | 'setToast'>) {
  const { t } = useTranslation()
  const viewer = useViewerParam()
  const openId = viewer.openId
  const active = openId ? (store.photo(openId) ?? extra(openId)) : undefined
  const index = openId ? list.findIndex((p) => p.id === openId) : -1
  const prevId = index > 0 ? list[index - 1]!.id : undefined
  const nextId = index >= 0 && index < list.length - 1 ? list[index + 1]!.id : undefined
  // The store's own row (favorites, edits) for the open photo and its neighbours, as the timeline does.
  useEffect(() => {
    if (!openId) return
    const ids = [openId]
    for (let i = Math.max(0, index - 2); i <= Math.min(list.length - 1, index + 2); i++) if (i >= 0) ids.push(list[i]!.id)
    void store.loadPhotos(ids)
  }, [store, openId, index, list])
  if (!active) return null
  const mine = active.server?.ownerName === null
  const step = (id: string | undefined) => id && viewer.step(id)
  return (
    <Viewer
      photo={active}
      hasPrev={!!prevId}
      hasNext={!!nextId}
      position={index >= 0 ? { index, total: list.length } : undefined}
      onPrev={() => step(prevId)}
      onNext={() => step(nextId)}
      onFirst={() => step(list[0]?.id)}
      onLast={() => step(list.at(-1)?.id)}
      onClose={viewer.close}
      onFavorite={
        mine
          ? (id) => {
              if (store.photo(id)) store.toggleFavorite(id)
              else void store.loadPhotos([id]).then(() => store.toggleFavorite(id))
            }
          : undefined
      }
      onShare={async (p) => {
        try {
          if ((await sharePhoto(p)) === 'downloaded') setToast(t('toast.saved', { name: p.name }))
        } catch {
          setToast(t('toast.shareFailed'))
        }
      }}
    />
  )
}

/** The query string without the map's position. */
function besidesPosition(search: string): string {
  const params = new URLSearchParams(search)
  params.delete('ll')
  params.delete('z')
  return params.toString()
}

function MapView({ view, store, query, setToast }: Props) {
  const { t, i18n } = useTranslation()
  const { scope, albumId } = useScope(view, query)
  const [params, setParams] = useSearchParams()
  const location = useLocation()
  // Read when the viewport timer fires; a change of them alone is not a new view.
  const urlRef = useRef({ params, setParams, location })
  urlRef.current = { params, setParams, location }
  const viewer = useViewerParam()
  const webgl = useMemo(hasWebGL, [])
  const [failure, setFailure] = useState<MapFailure | null>(null)
  const mapOn = webgl && failure === null

  const cache = useRef(new PointCache())
  const [cacheVersion, setCacheVersion] = useState(0)
  const [seed, setSeed] = useState<Seed>({ status: 'loading' })
  const [attempt, setAttempt] = useState(0)
  const [viewport, setViewport] = useState<Viewport | null>(null)
  /** The exact count of the current view when its fetch could not bring every photo. */
  const [capped, setCapped] = useState<{ bbox: BBox; total: number } | null>(null)
  const [fetching, setFetching] = useState(false)
  /** The first fetch of a scope is on its way (its photos are not known yet, which is not the same as none). */
  const [seeding, setSeeding] = useState(true)
  const [areaFailed, setAreaFailed] = useState(false)
  const [areaAttempt, setAreaAttempt] = useState(0)

  // The URL's position is read once per scope; later moves write it back.
  const initialPosition = useRef(parsePosition(params.get('ll'), params.get('z')))

  useEffect(() => {
    if (webgl) void loadCanvas()
  }, [webgl])

  // A new scope (album, search): start over with the counts and the newest photos anywhere.
  useEffect(() => {
    const abort = new AbortController()
    // The old scope's photos go at once; a map already on screen stays where it is.
    cache.current.clear()
    setCacheVersion((v) => v + 1)
    setSeed((s) => (s.status === 'ready' ? s : { status: 'loading' }))
    setCapped(null)
    setSeeding(true)
    Promise.all([fetchLocationCounts(scope, { signal: abort.signal }), fetchPoints(scope, null, { signal: abort.signal })])
      .then(([counts, world]) => {
        cache.current.add(world.points, WORLD, world.complete)
        setCacheVersion((v) => v + 1)
        setSeeding(false)
        const bounds = boundsOfPoints(world.points)
        const position = initialPosition.current
        setSeed((s) => ({
          status: 'ready',
          counts,
          complete: world.complete,
          start: s.status === 'ready' && s.start ? s.start : position ? { position } : bounds ? { bounds } : null,
        }))
      })
      .catch(() => {
        if (!abort.signal.aborted) setSeed({ status: 'error' })
      })
    return () => abort.abort()
  }, [scope, attempt])

  // After the map stops: the position into the URL, and the photos of the view unless they are all cached.
  useEffect(() => {
    if (!viewport) return
    const abort = new AbortController()
    const timer = setTimeout(() => {
      const position = formatPosition({ lat: viewport.center.lat, lon: viewport.center.lon, zoom: viewport.zoom })
      const url = urlRef.current
      // A navigation already under way (a link was just clicked) wins: writing the position then would undo it.
      const settled = window.location.pathname === url.location.pathname && besidesPosition(window.location.search) === besidesPosition(url.location.search)
      if (settled && (url.params.get('ll') !== position.ll || url.params.get('z') !== position.z)) {
        url.setParams(
          (p) => {
            const next = new URLSearchParams(p)
            next.set('ll', position.ll)
            next.set('z', position.z)
            return next
          },
          { replace: true, state: url.location.state },
        )
      }
      if (cache.current.covers(viewport.bbox)) {
        setCapped(null)
        setFetching(false)
        setAreaFailed(false)
        return
      }
      const area = padBBox(viewport.bbox, FETCH_PADDING)
      setFetching(true)
      setAreaFailed(false)
      fetchPoints(scope, area, { signal: abort.signal })
        .then(async (result) => {
          cache.current.add(result.points, area, result.complete)
          setCacheVersion((v) => v + 1)
          if (result.complete) setCapped(null)
          else setCapped({ bbox: viewport.bbox, total: await fetchCountIn(scope, viewport.bbox, { signal: abort.signal }) })
        })
        .catch(() => {
          if (!abort.signal.aborted) setAreaFailed(true)
        })
        .finally(() => {
          if (!abort.signal.aborted) setFetching(false)
        })
    }, VIEWPORT_DEBOUNCE_MS)
    return () => {
      clearTimeout(timer)
      abort.abort()
    }
  }, [viewport, scope, areaAttempt])

  // The cache is a ref; `cacheVersion` says when it changed.
  const points = useMemo(() => (cacheVersion >= 0 ? cache.current.all() : []), [cacheVersion])
  const inView = useMemo(() => (mapOn && viewport ? points.filter((p) => containsPoint(viewport.bbox, p.lat, p.lon)) : points), [mapOn, viewport, points])
  const listPhotos = useMemo(() => inView.map((p) => p.photo), [inView])
  const seedCounts = seed.status === 'ready' ? seed.counts : null
  const count = mapOn
    ? capped && viewport && capped.bbox === viewport.bbox
      ? capped.total
      : inView.length
    : seed.status === 'ready' && !seed.complete
      ? seed.counts.withLocation
      : inView.length

  // The count in view, announced once the map has settled (not on every frame of a pan).
  const [announcement, setAnnouncement] = useState('')
  useEffect(() => {
    if (seed.status !== 'ready' || seeding || fetching) return
    const timer = setTimeout(() => setAnnouncement(t('map.inView', { count })), 400)
    return () => clearTimeout(timer)
  }, [count, fetching, seeding, seed.status, t])

  const panel = useRef<HTMLElement>(null)
  const onViewport = useCallback((v: Viewport) => setViewport(v), [])
  const onOpen = useCallback((id: string) => viewer.open(id), [viewer])
  const extra = useCallback((id: string) => cache.current.get(id)?.photo, [])

  const albumName = albumId !== null ? store.albumName(albumId) : null
  const title = albumName ?? t('nav.map')
  const withoutLocation = seedCounts?.withoutLocation ?? 0
  // Keeps the search and the map's position, so "Back to the map" returns to the same place.
  const unlocated = new URLSearchParams(params)
  unlocated.delete('open')
  unlocated.set('place', 'none')
  const unlocatedLink = (
    <Link className="map-unlocated" to={{ search: unlocated.toString() }}>
      <Icon name="photos" />
      {t('map.withoutLocation', { count: withoutLocation })}
    </Link>
  )

  let body: ReactNode
  if (seed.status === 'loading') {
    body = (
      <p className="library-status" role="status">
        {t('map.loading')}
      </p>
    )
  } else if (seed.status === 'error') {
    body = (
      <div className="library-status" role="alert">
        <p>{t('map.loadFailed')}</p>
        <Button onClick={() => setAttempt((n) => n + 1)}>{t('error.retry')}</Button>
      </div>
    )
  } else if (!seeding && seed.complete && points.length === 0) {
    body = (
      <div className="empty">
        <Icon name="map" />
        <h2>{t('map.empty.title')}</h2>
        <p>
          {seed.counts.withLocation > 0
            ? t('map.empty.others')
            : query
              ? t('map.empty.search', { query })
              : t('map.empty.body')}
        </p>
      </div>
    )
  } else {
    const shown = listPhotos.slice(0, LIST_LIMIT)
    const more = count - shown.length
    body = (
      <>
        <button type="button" className="skip-link" onClick={() => panel.current?.focus()}>
          {t('map.skipToList')}
        </button>
        <div className={mapOn ? 'map-layout' : 'map-layout map-layout--list'}>
          {mapOn ? (
            <div className="map-stage">
              <Suspense
                fallback={
                  <p className="map-stage__status" role="status">
                    {t('map.loading')}
                  </p>
                }
              >
                <MapCanvas
                  styleUrl={`/api/maps/style.json?lang=${styleLang(i18n.resolvedLanguage)}`}
                  start={seed.start ?? { bounds: WORLD }}
                  points={points}
                  onViewport={onViewport}
                  onOpen={onOpen}
                  onFail={setFailure}
                />
              </Suspense>
            </div>
          ) : (
            <div className="map-fallback" role="note">
              <Icon name="map" />
              <p>{failure === 'style' ? t('map.styleFailed') : t('map.noWebgl')}</p>
            </div>
          )}
          <section ref={panel} className="map-panel" tabIndex={-1} aria-labelledby="map-panel-title">
            <h2 id="map-panel-title">{mapOn ? t('map.inViewTitle') : t('map.allTitle')}</h2>
            <p className="map-panel__count">{t('map.inView', { count })}</p>
            {areaFailed && (
              <div role="alert">
                <p>{t('map.areaFailed')}</p>
                <Button onClick={() => setAreaAttempt((n) => n + 1)}>{t('error.retry')}</Button>
              </div>
            )}
            {shown.length > 0 && <PhotoStrip photos={shown} label={t('map.listLabel')} onOpen={(p) => viewer.open(p.id)} />}
            {more > 0 && <p className="map-panel__more">{mapOn ? t('map.more', { count: more }) : t('map.moreList', { count: more })}</p>}
          </section>
        </div>
      </>
    )
  }

  return (
    <section className="content map-page">
      <Heading view={view} albumId={albumId} title={title} aside={withoutLocation > 0 ? unlocatedLink : undefined} />
      <div role="status" aria-live="polite" className="sr-only">
        {announcement}
      </div>
      {body}
      <ListViewer list={listPhotos} extra={extra} store={store} setToast={setToast} />
    </section>
  )
}

/** The photos without a location (`?place=none`), newest first, a page at a time. */
function UnlocatedList({ view, store, query, setToast }: Props) {
  const { t } = useTranslation()
  const { scope, albumId } = useScope(view, query)
  const viewer = useViewerParam()
  const [photos, setPhotos] = useState<Photo[]>([])
  const [cursor, setCursor] = useState<string | null>(null)
  const [status, setStatus] = useState<'loading' | 'ready' | 'error'>('loading')
  const [attempt, setAttempt] = useState(0)
  const [page, setPage] = useState(0)
  const [total, setTotal] = useState<number | null>(null)
  const pageCursor = useRef<string | null>(null)

  useEffect(() => {
    const abort = new AbortController()
    setStatus('loading')
    const counts = page === 0 ? fetchLocationCounts(scope, { signal: abort.signal }).then((c) => setTotal(c.withoutLocation)) : Promise.resolve()
    Promise.all([fetchUnlocated(scope, pageCursor.current, { signal: abort.signal }), counts])
      .then(([result]) => {
        setPhotos((prev) => (page === 0 ? result.photos : [...prev, ...result.photos]))
        setCursor(result.nextCursor)
        setStatus('ready')
      })
      .catch(() => {
        if (!abort.signal.aborted) setStatus('error')
      })
    return () => abort.abort()
  }, [scope, page, attempt])

  const [params] = useSearchParams()
  const back = new URLSearchParams(params)
  back.delete('place')
  back.delete('open')
  const extra = useCallback((id: string) => photos.find((p) => p.id === id), [photos])
  const albumName = albumId !== null ? store.albumName(albumId) : null

  return (
    <section className="content map-page">
      <Heading view={view} albumId={albumId} title={t('map.unlocated.title')} aside={<p>{t('library.photoCount', { count: total ?? photos.length })}</p>} />
      <Link className="map-unlocated" to={{ search: back.toString() }}>
        <Icon name="map" />
        {albumName ? t('map.unlocated.backAlbum', { name: albumName }) : t('map.unlocated.back')}
      </Link>
      {photos.length > 0 && <PhotoStrip photos={photos} label={t('map.unlocated.title')} onOpen={(p) => viewer.open(p.id)} />}
      {status === 'loading' && (
        <p className="library-status" role="status">
          {t('library.loading')}
        </p>
      )}
      {status === 'error' && (
        <div className="library-status" role="alert">
          <p>{t('library.loadFailed')}</p>
          <Button onClick={() => setAttempt((n) => n + 1)}>{t('error.retry')}</Button>
        </div>
      )}
      {status === 'ready' && photos.length === 0 && (
        <div className="empty">
          <Icon name="map" />
          <h2>{t('map.unlocated.empty')}</h2>
        </div>
      )}
      {status === 'ready' && cursor && (
        <div className="grid-more">
          <Button
            onClick={() => {
              pageCursor.current = cursor
              setPage((n) => n + 1)
            }}
          >
            {t('library.loadMore')}
          </Button>
        </div>
      )}
      <ListViewer list={photos} extra={extra} store={store} setToast={setToast} />
    </section>
  )
}
