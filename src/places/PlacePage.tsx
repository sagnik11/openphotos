/**
 * The page of one place (OP-046, 07 section 3.3): a country, a region, a city or a personal place. The header has its
 * name, count, dates, a small map, the visits and what is in it or near it; below are its photos in the standard
 * views with the filter bar (`LibraryPage` with the place as its scope).
 */
import { lazy, Suspense, useEffect, useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Link, useNavigate, useParams } from 'react-router'
import { Icon } from '../components/Icon'
import { NotFound } from '../components/NotFound'
import { useFilters } from '../filters/useFilters'
import { writeFilters } from '../filters/model'
import { formatNumber } from '../i18n/format'
import type { BBox } from '../map/geo'
import { circleBounds } from '../map/overlay'
import { fetchPoints, type Located } from '../map/points'
import { useTheme } from '../theme'
import { hasWebGL, mapStyleUrl } from '../map/support'
import { LibraryPage, type LibraryContext } from '../pages/LibraryPage'
import { Button } from '../ui/Button'
import { cx } from '../ui/cx'
import { Loading } from '../ui/Loading'
import { usePlace, type Place, type PlaceDetail, type PlaceEntry, type Visit } from './api'
import { PlaceCredit } from './PlaceCredit'
import { DeletePlaceDialog, PersonalPlaceDialog, RenamePlaceDialog } from './PlaceDialogs'
import { formatDates, formatDistance, placeName } from './names'
import './places.css'

const MiniMap = lazy(() => import('../map/MiniMap'))

/** Visits shown before "Show all". */
const FIRST_VISITS = 12
/** What a place without photos shows of the map around it. */
const AROUND_M = 25_000

export function PlacePage(props: LibraryContext) {
  const { placeId = '' } = useParams()
  if (props.store.mode !== 'server') return <NotFound />
  return <PlaceView key={placeId} id={placeId} {...props} />
}

function PlaceView({ id, ...ctx }: LibraryContext & { id: string }) {
  const { t } = useTranslation()
  const { data, status, reload } = usePlace(id, ctx.store)
  if (status === 'loading') {
    return (
      <section className="content">
        <Loading shape="page" label={t('places.loadingOne')} />
      </section>
    )
  }
  if (!data) {
    return (
      <section className="content">
        <div className="empty" role={status === 'missing' ? 'status' : 'alert'}>
          <Icon name="place" />
          <h1>{status === 'missing' ? t('places.gone') : t('places.loadFailed')}</h1>
          {status !== 'missing' && <Button onClick={reload}>{t('error.retry')}</Button>}
          <Link className="btn btn--secondary" to="/places">
            {t('places.backToPlaces')}
          </Link>
        </div>
      </section>
    )
  }
  // A personal place that moved or grew holds other photos: a new page asks for them again.
  const { lat, lon, radiusM } = data.place
  return (
    <LibraryPage
      key={radiusM === null ? id : `${lat},${lon},${radiusM}`}
      {...ctx}
      view="places"
      place={{ id, title: placeName(data.place), header: <PlaceHeader detail={data} reload={reload} {...ctx} /> }}
    />
  )
}

type Dialog = 'rename' | 'edit' | 'delete' | null

function PlaceHeader({ detail, reload, setToast }: { detail: PlaceDetail; reload: () => void } & LibraryContext) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const { state } = useFilters()
  const { place } = detail
  const [dialog, setDialog] = useState<Dialog>(null)
  const name = placeName(place)
  const personal = place.kind === 'personal'
  const parents = [place.country, place.region].filter((p) => p !== null)
  const mapSearch = writeFilters(new URLSearchParams(), { ...state, places: [place.id], location: null, uploadedBy: [] }).toString()
  const dates = formatDates(detail.firstTakenAt, detail.lastTakenAt)
  const listTitle = detail.children.length > 0 ? t('places.placesIn', { name }) : t('places.nearby')

  return (
    <>
      <header className="place-header">
        <div className="place-header__text">
          <nav className="place-crumbs" aria-label={t('places.breadcrumb')}>
            <ol>
              <li>
                <Link to="/places">{t('nav.places')}</Link>
              </li>
              {parents.map((p) => (
                <li key={p.id}>
                  <Link to={`/places/${encodeURIComponent(p.id)}`}>{placeName(p)}</Link>
                </li>
              ))}
            </ol>
          </nav>
          <h1>{name}</h1>
          <p className="place-header__facts">
            {t('library.photoCount', { count: detail.count })}
            {dates && <span>{dates}</span>}
            {place.customName !== null && <span>{t('places.originally', { name: place.name })}</span>}
            {personal && place.radiusM !== null && <span>{t('places.within', { distance: formatDistance(place.radiusM) })}</span>}
          </p>
          <div className="album-tools">
            {detail.count > 0 && (
              <Link className="btn btn--secondary" to={{ pathname: '/map', search: mapSearch }}>
                <Icon name="map" />
                {t('viewer.info.showOnMap')}
              </Link>
            )}
            {personal ? (
              <>
                <Button variant="ghost" onClick={() => setDialog('edit')}>
                  {t('places.personal.edit')}
                </Button>
                <Button variant="ghost" onClick={() => setDialog('delete')}>
                  {t('places.personal.delete')}
                </Button>
              </>
            ) : (
              <Button variant="ghost" onClick={() => setDialog('rename')}>
                {t('places.rename.action')}
              </Button>
            )}
          </div>
          <PlaceCredit attribution={detail.attribution} />
        </div>
        <PlaceMap detail={detail} search={mapSearch} />
      </header>
      {detail.visits.length > 1 && <Visits visits={detail.visits} total={detail.visitCount} />}
      {(detail.children.length > 0 || detail.nearby.length > 0) && (
        <section className="place-others" aria-labelledby="place-others-title">
          <h2 id="place-others-title">{listTitle}</h2>
          <PlaceChips places={detail.children.length > 0 ? detail.children : detail.nearby} />
        </section>
      )}
      {dialog === 'rename' && (
        <RenamePlaceDialog
          place={place}
          onClose={() => setDialog(null)}
          onDone={(next) => {
            reload()
            setToast(next.customName === null ? t('places.rename.wasReset', { name: next.name }) : t('places.rename.done', { name: next.customName }))
          }}
        />
      )}
      {dialog === 'edit' && (
        <PersonalPlaceDialog
          place={place}
          onClose={() => setDialog(null)}
          onDone={(next) => {
            reload()
            setToast(t('places.personal.saved', { name: next.name }))
          }}
        />
      )}
      {dialog === 'delete' && (
        <DeletePlaceDialog
          place={place}
          onClose={() => setDialog(null)}
          onDone={() => {
            setToast(t('places.personal.deleted', { name: place.name }))
            void navigate('/places', { replace: true })
          }}
        />
      )}
    </>
  )
}

/** Links to other places with their number of photos and, for nearby ones, how far they are. */
function PlaceChips({ places }: { places: Array<PlaceEntry & { distanceKm?: number }> }) {
  const { t } = useTranslation()
  return (
    <ul className="place-chips" role="list">
      {places.map((p) => (
        <li key={p.id}>
          <Link to={`/places/${encodeURIComponent(p.id)}`}>
            <b>{placeName(p)}</b>
            <span>
              {t('library.photoCount', { count: p.count })}
              {p.distanceKm !== undefined && ` · ${formatDistance(p.distanceKm * 1000)}`}
            </span>
          </Link>
        </li>
      ))}
    </ul>
  )
}

/** Each visit sets the date filter to its days; the active one takes it off again. */
function Visits({ visits, total }: { visits: Visit[]; total: number }) {
  const { t } = useTranslation()
  const { state, set } = useFilters()
  const [all, setAll] = useState(false)
  const shown = all ? visits : visits.slice(0, FIRST_VISITS)
  return (
    <section className="place-others" aria-labelledby="place-visits-title">
      <h2 id="place-visits-title">{t('places.visits', { count: total })}</h2>
      <div className="place-chips">
        {shown.map((visit) => {
          const from = visit.firstTakenAt.slice(0, 10)
          const to = visit.lastTakenAt.slice(0, 10)
          const active = state.from === from && state.to === to
          return (
            <button
              key={visit.firstTakenAt}
              type="button"
              aria-pressed={active}
              className={cx(active && 'is-active')}
              onClick={() => set((s) => ({ ...s, years: [], months: [], onThisDay: null, from: active ? null : from, to: active ? null : to }))}
            >
              <b>{formatDates(visit.firstTakenAt, visit.lastTakenAt)}</b>
              <span aria-hidden="true">{formatNumber(visit.count)}</span>
              <span className="sr-only">{t('library.photoCount', { count: visit.count })}</span>
            </button>
          )
        })}
        {!all && visits.length > FIRST_VISITS && (
          <Button variant="ghost" onClick={() => setAll(true)}>
            {t('places.showAllVisits', { count: visits.length })}
          </Button>
        )}
      </div>
      {all && total > visits.length && <p className="places-section__hint">{t('places.latestVisits', { count: visits.length })}</p>}
    </section>
  )
}

/** The frame of the small map: the circle of a personal place, else the photos, else the place's surroundings. */
function frameOf(place: Place, bounds: BBox | null): BBox {
  if (place.radiusM !== null) return circleBounds(place, place.radiusM)
  return bounds ?? circleBounds(place, AROUND_M)
}

/** The small map with a link to the full one over it. Nothing where the browser cannot draw it. */
function PlaceMap({ detail, search }: { detail: PlaceDetail; search: string }) {
  const { t, i18n } = useTranslation()
  const theme = useTheme()
  const { place, bounds, count } = detail
  const webgl = useMemo(hasWebGL, [])
  const [failed, setFailed] = useState(false)
  const [points, setPoints] = useState<Located[]>([])
  const drawn = webgl && !failed

  // The newest photos of the place, one request; again when its count changes.
  useEffect(() => {
    if (!drawn || count === 0) return
    const abort = new AbortController()
    fetchPoints({ albumId: null, q: '', filter: { placeIds: [place.id] } }, null, { signal: abort.signal, maxPages: 1 }).then(
      (result) => setPoints(result.points),
      () => {},
    )
    return () => abort.abort()
  }, [drawn, place.id, count])

  const frame = useMemo(() => frameOf(place, bounds), [place, bounds])
  const circle = useMemo(() => (place.radiusM === null ? null : { lat: place.lat, lon: place.lon, radiusM: place.radiusM }), [place])
  if (!drawn) return null
  return (
    <div className="mini-map">
      <Suspense fallback={<Loading shape="stage" label={t('map.loading')} />}>
        <MiniMap styleUrl={mapStyleUrl(i18n.resolvedLanguage, theme)} bounds={frame} points={points} circle={circle} onFail={() => setFailed(true)} />
      </Suspense>
      <Link className="mini-map__link" to={{ pathname: '/map', search }} aria-label={t('places.openOnMap', { name: placeName(place) })} />
    </div>
  )
}
