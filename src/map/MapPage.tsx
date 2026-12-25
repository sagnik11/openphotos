/**
 * The Map page (OP-045, 07 section 2): the library's geotagged photos on a map, clustered, with the photos in view as
 * a list beside it. `/map` is the whole library; `/albums/:albumId/map` and `/shared/:albumId/map` one album.
 *
 * The search and the filters of the URL apply here as on the timeline, with the same filter bar (OP-037). The photos
 * without a location are the timeline's Location filter (`loc=no`).
 *
 * What it loads, in order: the newest geotagged photos anywhere (`points.ts`), which give the first view (the URL's
 * `ll`/`z`, else the photos' bounds); then MapLibre (lazy, only with WebGL), and on every pan or zoom, after a short
 * pause, the photos of the new view unless the cache already holds them all. Without WebGL, or when the map cannot
 * load its style, the list stands alone.
 */
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { Link, useLocation, useNavigate, useParams, useSearchParams } from 'react-router'
import { FilterBar } from '../components/FilterBar'
import { Icon } from '../components/Icon'
import { NotFound } from '../components/NotFound'
import { Viewer } from '../components/Viewer'
import { ViewerWait } from '../components/ViewerWait'
import { ViewSwitcher } from '../components/ViewSwitcher'
import { VIEW_PARAM, writeViewMode, type ViewMode } from '../filters/viewMode'
import { clickDownload } from '../download'
import { downloadForeign } from '../download/foreign'
import { useFacets } from '../filters/facets'
import { picturesShown } from '../grid/firstPictures'
import { activeFilterCount, clearAll, toServerFilter, writeFilters, type ServerFilter } from '../filters/model'
import { useFilters } from '../filters/useFilters'
import { useViewerParam } from '../hooks/useViewerParam'
import type { LibraryContext } from '../pages/LibraryPage'
import { useSharePhoto } from '../share/useSharePhoto'
import type { Photo } from '../types'
import { Button } from '../ui/Button'
import { Loading, LoadFailed } from '../ui/Loading'
import { boundsOfPoints, containsPoint, formatPosition, padBBox, parsePosition, WORLD, type BBox } from './geo'
import type { MapFailure, MapStart, Viewport } from './MapCanvas'
import { fetchCountIn, fetchPoints, PointCache, scopeBody, type MapScope } from './points'
import { PhotoStrip } from './PhotoStrip'
import { useTheme } from '../theme'
import { hasWebGL, mapStyleUrl } from './support'
import './map.css'

const loadCanvas = () => import('./MapCanvas')
const MapCanvas = lazy(loadCanvas)

/** A pause after the map stops moving before the photos of the new view are fetched. */
export const VIEWPORT_DEBOUNCE_MS = 300
/** A view's fetch covers this much more on every side, so a small pan needs none. */
const FETCH_PADDING = 0.25
/** The list beside the map shows at most this many photos; zooming in shows the rest. */
export const LIST_LIMIT = 120

type Props = LibraryContext & { view: 'photos' | 'albums' | 'shared' }

type Seed =
  | { status: 'loading' }
  | { status: 'error' }
  | { status: 'ready'; start: MapStart | null; complete: boolean }

export function MapPage(props: Props) {
  if (props.store.mode !== 'server') return <NotFound />
  return <MapView {...props} />
}

function useScope(view: Props['view'], query: string, filterKey: string): { scope: MapScope; albumId: string | null } {
  const { albumId } = useParams()
  const album = view !== 'photos' && albumId !== undefined ? albumId : null
  const scope = useMemo(() => ({ albumId: album, q: query, filter: JSON.parse(filterKey) as ServerFilter }), [album, query, filterKey])
  return { scope, albumId: album }
}

/** The timeline of the same photos: the library, or the album. */
const timelinePath = (view: Props['view'], albumId: string | null) =>
  albumId === null ? '/' : `/${view === 'shared' ? 'shared' : 'albums'}/${encodeURIComponent(albumId)}`

/** The page heading: "Map", or the album's name with a link back to it. */
function Heading({ view, albumId, title, aside }: { view: Props['view']; albumId: string | null; title: string; aside?: ReactNode }) {
  const { t } = useTranslation()
  const search = writeFilters(new URLSearchParams(), useFilters().state).toString()
  return (
    <div className="section-heading">
      <div>
        {albumId !== null && (
          <Link className="back-link" to={{ pathname: timelinePath(view, albumId), search }}>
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
  const sharing = useSharePhoto(setToast)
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
  if (!openId) return null
  if (!active) return <ViewerWait state={store.photoState(openId)} onRetry={() => void store.loadPhotos([openId])} onClose={viewer.close} />
  const mine = active.server?.ownerName === null
  const step = (id: string | undefined) => id && viewer.step(id)
  return (
    <>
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
        onDownload={(url) => void downloadForeign(url, clickDownload, t, setToast)}
        onShare={sharing.share}
      />
      {sharing.dialog}
    </>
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
  const theme = useTheme()
  const filters = useFilters()
  const { invalid, set: setFilters } = filters
  // Every photo here has a location, so that filter (and the place "No location") is neither applied nor shown.
  // On an album's map the scope is that album: an album filter would widen it.
  const onAlbum = useParams().albumId !== undefined && view !== 'photos'
  const filterState = useMemo(
    () => ({ ...filters.state, places: filters.state.places.filter((p) => p !== 'none'), location: null, albums: onAlbum ? [] : filters.state.albums, personIds: [], peopleMatch: 'any' as const, tagIds: [], tagsMatch: 'any' as const }),
    [filters.state, onAlbum],
  )
  const { scope, albumId } = useScope(view, query, JSON.stringify(toServerFilter(filterState)))
  // One answer for the filter bar's counts and for how many photos have no location.
  useEffect(picturesShown, []) // the map has none to wait for
  const facets = useFacets(useMemo(() => scopeBody(scope), [scope]))
  const [params, setParams] = useSearchParams()
  const location = useLocation()
  const navigate = useNavigate()
  // Back to the timeline, list or bento grid of the same photos (the page the map was opened from), filters kept.
  const showAs = (next: ViewMode) => {
    writeViewMode(view, next)
    const search = writeFilters(new URLSearchParams(), filters.state)
    if (next !== 'timeline') search.set(VIEW_PARAM, next)
    void navigate({ pathname: timelinePath(view, albumId), search: search.toString() })
  }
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

  // A link with values that cannot be read: say so once, and show the URL of what was kept (as the timeline does).
  useEffect(() => {
    if (!invalid) return
    setToast(t('filters.invalidLink'))
    setFilters((s) => s, { replace: true })
  }, [invalid, setFilters, setToast, t])

  // The URL's position is read once per scope; later moves write it back.
  const initialPosition = useRef(parsePosition(params.get('ll'), params.get('z')))

  useEffect(() => {
    if (webgl) void loadCanvas()
  }, [webgl])

  // A new scope (album, search, filters): start over with the newest photos anywhere.
  useEffect(() => {
    const abort = new AbortController()
    // The old scope's photos go at once; a map already on screen stays where it is.
    cache.current.clear()
    setCacheVersion((v) => v + 1)
    setSeed((s) => (s.status === 'ready' ? s : { status: 'loading' }))
    setCapped(null)
    setSeeding(true)
    fetchPoints(scope, null, { signal: abort.signal })
      .then((world) => {
        cache.current.add(world.points, WORLD, world.complete)
        setCacheVersion((v) => v + 1)
        setSeeding(false)
        const bounds = boundsOfPoints(world.points)
        const position = initialPosition.current
        setSeed((s) => ({
          status: 'ready',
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
  const counts = facets.data?.facets.location
  const count = mapOn
    ? capped && viewport && capped.bbox === viewport.bbox
      ? capped.total
      : inView.length
    : seed.status === 'ready' && !seed.complete
      ? (counts?.withLocation ?? inView.length)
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
  const withoutLocation = counts?.withoutLocation ?? 0
  // Another person's photo without a location may have one that its owner does not share (OP-063), so where there can
  // be such photos the page does not claim to know.
  const others = albumId !== null && (view === 'shared' || (facets.data?.facets.uploadedBy.length ?? 0) > 1)
  const unlocated = writeFilters(new URLSearchParams(), { ...filters.state, location: 'without' })
  const unlocatedLink = (
    <Link className="map-unlocated" to={{ pathname: timelinePath(view, albumId), search: unlocated.toString() }}>
      <Icon name="photos" />
      {others ? t('map.withoutLocationShared', { count: withoutLocation }) : t('map.withoutLocation', { count: withoutLocation })}
    </Link>
  )

  let body: ReactNode
  if (seed.status === 'loading') {
    body = (
      <div className="map-layout">
        <div className="map-stage">
          <Loading shape="stage" label={t('map.loadingPhotos')} />
        </div>
        <div className="map-panel" aria-hidden="true" />
      </div>
    )
  } else if (seed.status === 'error') {
    body = (
      <LoadFailed message={t('map.loadFailed')} onRetry={() => setAttempt((n) => n + 1)} />
    )
  } else if (!seeding && seed.complete && points.length === 0 && activeFilterCount({ ...filterState, q: '' }) > 0) {
    body = (
      <div className="empty" role="status">
        <Icon name="search" />
        <h2>{t('filters.empty.title')}</h2>
        <p>{t('filters.empty.body')}</p>
        <Button onClick={() => setFilters(clearAll(filterState))}>{t('filters.clearAll')}</Button>
      </div>
    )
  } else if (!seeding && seed.complete && points.length === 0) {
    body = (
      <div className="empty">
        <Icon name="map" />
        <h2>{t('map.empty.title')}</h2>
        <p>
          {others ? t('map.empty.others') : query ? t('map.empty.search', { query }) : t('map.empty.body')}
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
                fallback={<Loading shape="stage" label={t('map.loading')} />}
              >
                <MapCanvas
                  styleUrl={mapStyleUrl(i18n.resolvedLanguage, theme)}
                  start={seed.start ?? { bounds: WORLD }}
                  points={points}
                  onViewport={onViewport}
                  onOpen={onOpen}
                  onFail={setFailure}
                />
              </Suspense>
              {/* Not a live region: the count is announced once the map has settled. */}
              {(fetching || seeding) && <Loading quiet className="map-stage__busy" label={t('map.loadingArea')} />}
            </div>
          ) : (
            <div className="map-fallback" role="note">
              <Icon name="map" />
              <p>{failure === 'style' ? t('map.styleFailed') : t('map.noWebgl')}</p>
            </div>
          )}
          <section ref={panel} className="map-panel" tabIndex={-1} aria-labelledby="map-panel-title">
            <h2 id="map-panel-title">{mapOn ? t('map.inViewTitle') : t('map.allTitle')}</h2>
            <p className="map-panel__count">{(seeding || fetching) && count === 0 ? t('map.loadingPhotos') : t('map.inView', { count })}</p>
            {areaFailed && (
              <LoadFailed inline message={t('map.areaFailed')} onRetry={() => setAreaAttempt((n) => n + 1)} />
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
      <Heading view={view} albumId={albumId} title={title} aside={
          <div className="map-aside">
            {albumId === null && (
              <Link className="map-unlocated" to="/places">
                <Icon name="place" />
                {t('nav.places')}
              </Link>
            )}
            {withoutLocation > 0 && unlocatedLink}
          </div>
        } />
      <div role="status" aria-live="polite" className="sr-only">
        {announcement}
      </div>
      <FilterBar map state={filterState} onChange={setFilters} facets={facets} count={null} uploaders={false} views={<ViewSwitcher value="map" onChange={showAs} />} />
      {body}
      <ListViewer list={listPhotos} extra={extra} store={store} setToast={setToast} />
    </section>
  )
}

