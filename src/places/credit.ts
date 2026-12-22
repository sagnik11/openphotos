import type { Attribution } from './api'

/**
 * The credit the GeoNames data needs (CC BY 4.0), for the places whose answer does not carry it (a photo's details,
 * the filter counts, About). The same as `attribution` of `/api/places`; names.test.ts compares it with the server's.
 */
export const GEONAMES: Attribution = {
  text: 'Place names from GeoNames',
  url: 'https://www.geonames.org/',
  license: 'CC-BY-4.0',
  licenseUrl: 'https://creativecommons.org/licenses/by/4.0/',
}
