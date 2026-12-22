import { useTranslation } from 'react-i18next'
import { Link } from 'react-router'
import type { Place } from './api'
import { PlaceCredit } from './PlaceCredit'
import { placeName } from './names'

type Props = {
  place: Place | null | undefined
  personal: Array<{ id: string; name: string }> | undefined
  /** The user's own photo: its place has a page with it in. Someone else's does not. */
  own: boolean
}

/** Where the photo was taken, in the viewer's info panel: the user's own places, then "Palolem, Goa, India", as links. */
export function PlaceInfo({ place, personal = [], own }: Props) {
  const { t } = useTranslation()
  const named = place ? [place, place.region, place.country].filter((p) => p !== null) : []
  if (named.length === 0 && personal.length === 0) return null
  const link = (id: string, name: string) => (own ? <Link to={`/places/${encodeURIComponent(id)}`}>{name}</Link> : name)
  return (
    <div className="info-row info-row--place">
      <dt>{t('viewer.info.place')}</dt>
      <dd>
        <ul className="info-albums">
          {personal.map((p) => (
            <li key={p.id}>{link(p.id, p.name)}</li>
          ))}
          {named.map((p) => (
            <li key={p.id}>{link(p.id, placeName(p))}</li>
          ))}
        </ul>
        {named.length > 0 && <PlaceCredit />}
      </dd>
    </div>
  )
}
