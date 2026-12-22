import type { Attribution } from './api'
import { GEONAMES } from './credit'
import './PlaceFacet.css'

/** "Place names from GeoNames (CC-BY-4.0)", with links that open only when clicked. Shown wherever places are listed. */
export function PlaceCredit({ attribution = GEONAMES }: { attribution?: Attribution }) {
  return (
    <p className="place-credit">
      <a href={attribution.url} target="_blank" rel="noopener noreferrer">
        {attribution.text}
      </a>{' '}
      (
      <a href={attribution.licenseUrl} target="_blank" rel="noopener noreferrer license">
        {attribution.license}
      </a>
      )
    </p>
  )
}
