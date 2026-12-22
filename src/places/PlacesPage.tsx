/**
 * The Places page (OP-046, 07 section 3.2): how many photos have no location, the user's own places, then every
 * country with its regions and cities, each with a cover, the dates and the number of photos. All from one answer
 * (`GET /api/places`), which counts only the user's own photos.
 */
import { useMemo, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { Link, useNavigate, useSearchParams } from 'react-router'
import { Icon } from '../components/Icon'
import { NotFound } from '../components/NotFound'
import type { LibraryContext } from '../pages/LibraryPage'
import { mediaUrl } from '../store/rows'
import { Button } from '../ui/Button'
import { cx } from '../ui/cx'
import { Loading, LoadFailed } from '../ui/Loading'
import { SegmentedControl } from '../ui/SegmentedControl'
import { PLACE_SORTS, usePlaces, type PlaceEntry, type PlaceSort, type PlacesAnswer } from './api'
import { PlaceCredit } from './PlaceCredit'
import { PersonalPlaceDialog } from './PlaceDialogs'
import { answersTo, formatDates, placeName } from './names'
import './places.css'

/** The order's URL parameter (`sort` is the photos' order); absent for `count`. */
const ORDER_PARAM = 'order'
/** With this many countries or fewer, each is open at first. */
const OPEN_COUNTRIES = 4

export function PlacesPage(props: LibraryContext) {
  if (props.store.mode !== 'server') return <NotFound />
  return <PlacesView {...props} />
}

type Node = PlaceEntry & { children: Node[] }

const leaf = (entry: PlaceEntry, children: Node[] = []): Node => ({ ...entry, children })

/** Regions first, then the cities in no region, each in the server's order. */
const nodesOf = (data: PlacesAnswer): Node[] =>
  data.countries.map((c) => leaf(c, [...c.regions.map((r) => leaf(r, r.cities.map((city) => leaf(city)))), ...c.cities.map((city) => leaf(city))]))

/** What answers to the text, under what contains it; a match keeps everything in it. */
function matching(nodes: Node[], text: string): Node[] {
  return nodes.flatMap((node) => {
    if (answersTo(node, text)) return [node]
    const children = matching(node.children, text)
    return children.length > 0 ? [{ ...node, children }] : []
  })
}

/** The cover, the name and the dates of a place, and how many photos: one link. */
function PlaceLink({ entry }: { entry: PlaceEntry }) {
  const { t } = useTranslation()
  const { cover } = entry
  return (
    <Link className="place-row" to={`/places/${encodeURIComponent(entry.id)}`}>
      <span className="place-row__cover">
        {cover?.thumb ? <img src={mediaUrl(cover.assetId, 'thumb', cover.thumb)} alt="" loading="lazy" decoding="async" /> : <Icon name="place" />}
      </span>
      <span className="place-row__text">
        <b>{placeName(entry)}</b>
        {entry.customName !== null && <span className="place-row__sub">{entry.name}</span>}
        <span className="place-row__sub">{formatDates(entry.firstTakenAt, entry.lastTakenAt)}</span>
      </span>
      <span className="place-row__count">{t('library.photoCount', { count: entry.count })}</span>
    </Link>
  )
}

function PlacesView({ store, setToast }: LibraryContext) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const asked = params.get(ORDER_PARAM)
  const sort: PlaceSort = PLACE_SORTS.find((s) => s === asked) ?? 'count'
  const { data, status, stale, reload } = usePlaces(sort, store)
  const [text, setText] = useState('')
  const [toggled, setToggled] = useState<ReadonlyMap<string, boolean>>(new Map())
  const [adding, setAdding] = useState(false)

  const nodes = useMemo(() => (data ? nodesOf(data) : []), [data])
  const found = useMemo(() => matching(nodes, text), [nodes, text])
  const personal = (data?.personal ?? []).filter((p) => answersTo(p, text))
  const searching = text.trim() !== ''
  const isOpen = (node: Node) => toggled.get(node.id) ?? (searching || node.kind !== 'country' || nodes.length <= OPEN_COUNTRIES)

  const setSort = (next: PlaceSort) =>
    setParams(
      (p) => {
        const out = new URLSearchParams(p)
        if (next === 'count') out.delete(ORDER_PARAM)
        else out.set(ORDER_PARAM, next)
        return out
      },
      { replace: true },
    )

  const branch = (list: Node[], label: string): ReactNode => (
    <ul className="place-list" role="list" aria-label={label}>
      {list.map((node) => {
        const open = isOpen(node)
        const inside = t('places.placesIn', { name: placeName(node) })
        return (
          <li key={node.id} className={`place-list__${node.kind}`}>
            <div className="place-list__row">
              <PlaceLink entry={node} />
              {node.children.length > 0 && (
                <Button
                  iconOnly
                  variant="ghost"
                  aria-expanded={open}
                  aria-label={inside}
                  onClick={() => setToggled((m) => new Map(m).set(node.id, !open))}
                >
                  <Icon name={open ? 'chevron-up' : 'chevron-down'} />
                </Button>
              )}
            </div>
            {open && node.children.length > 0 && branch(node.children, inside)}
          </li>
        )
      })}
    </ul>
  )

  let body: ReactNode
  if (status === 'loading') {
    body = <Loading shape="rows" count={5} label={t('places.loading')} />
  } else if (!data) {
    body = <LoadFailed message={t('places.loadFailed')} onRetry={reload} />
  } else {
    const special = (id: 'none' | 'unnamed', count: number, search: string) => (
      <li>
        <Link className="place-row" to={{ pathname: '/', search }}>
          <span className="place-row__cover">
            <Icon name={id === 'none' ? 'photos' : 'place'} />
          </span>
          <span className="place-row__text">
            <b>{t(`places.special.${id}`)}</b>
            <span className="place-row__sub">{t(`places.specialHint.${id}`)}</span>
          </span>
          <span className="place-row__count">{t('library.photoCount', { count })}</span>
        </Link>
      </li>
    )
    body = (
      <>
        <ul className="place-list place-list--special" role="list" aria-label={t('places.withoutPlace')}>
          {special('none', data.noLocation, '?loc=no')}
          {data.unnamed > 0 && special('unnamed', data.unnamed, '?place=unnamed')}
        </ul>
        <div className="places-tools">
          <input
            type="search"
            className="input"
            aria-label={t('places.find')}
            placeholder={t('places.find')}
            value={text}
            onChange={(e) => {
              setText(e.target.value)
              setToggled(new Map())
            }}
          />
          <SegmentedControl<PlaceSort>
            aria-label={t('places.sort.label')}
            value={sort}
            onChange={setSort}
            options={PLACE_SORTS.map((value) => ({ value, label: t(`places.sort.${value}`) }))}
          />
        </div>
        <section className="places-section" aria-labelledby="places-yours">
          <div className="places-section__head">
            <h2 id="places-yours">{t('places.yours')}</h2>
            <Button onClick={() => setAdding(true)}>
              <Icon name="plus" />
              {t('places.personal.new')}
            </Button>
          </div>
          {personal.length > 0 ? (
            branch(
              personal.map((p) => leaf(p)),
              t('places.yours'),
            )
          ) : (
            <p className="places-section__hint">{searching && data.personal.length > 0 ? t('places.noMatch', { text: text.trim() }) : t('places.personal.none')}</p>
          )}
        </section>
        <section className={cx('places-section', stale && 'is-stale')} aria-busy={stale || undefined} aria-labelledby="places-countries">
          <h2 id="places-countries">{t('places.countries')}</h2>
          {found.length > 0 ? (
            branch(found, t('places.countries'))
          ) : (
            <p className="places-section__hint" role="status">
              {searching ? t('places.noMatch', { text: text.trim() }) : t('places.empty')}
            </p>
          )}
        </section>
        <PlaceCredit attribution={data.attribution} />
      </>
    )
  }

  return (
    <section className="content places-page">
      <div className="section-heading">
        <div>
          <p className="eyebrow">{t('library.eyebrow')}</p>
          <h1>{t('nav.places')}</h1>
        </div>
        <Link className="btn btn--secondary" to="/map">
          <Icon name="map" />
          {t('places.openMap')}
        </Link>
      </div>
      {body}
      {adding && (
        <PersonalPlaceDialog
          place={null}
          onClose={() => setAdding(false)}
          onDone={(place) => {
            setToast(t('places.personal.created', { name: place.name }))
            void navigate(`/places/${encodeURIComponent(place.id)}`)
          }}
        />
      )}
    </section>
  )
}
