import type { TFunction } from 'i18next'
import { useTranslation } from 'react-i18next'
import { Link } from 'react-router'
import { chipLabel } from '../components/chipLabel'
import { Icon } from '../components/Icon'
import { chipsOf } from '../filters/model'
import { LoadFailed, Loading } from '../ui/Loading'
import { fromSaved, smartAlbumLink, useSmartAlbums, type SmartAlbum } from './api'
import './smart.css'

/** Names that only the counts know: without them the card says which filter it is, not the value. */
const NAMED_ELSEWHERE = ['place', 'uploadedBy', 'album', 'person', 'tag']
/** Places that are no place. */
const SPECIAL = ['none', 'unnamed']

/** What a smart album holds, in the words of the filter bar's chips. */
function describe(album: SmartAlbum, t: TFunction, albumName: (id: string) => string | null): string {
  const parts = chipsOf(fromSaved(album)).map((chip) => {
    if (chip.kind !== 'value' || !NAMED_ELSEWHERE.includes(chip.field) || SPECIAL.includes(chip.value)) return chipLabel(chip, t, null)
    const facet = t(`filters.facet.${chip.facet}`)
    const name = chip.field === 'album' ? albumName(chip.value) : null
    return name === null ? facet : t('filters.chip.value', { facet, value: name })
  })
  if (album.filter.favorite) parts.unshift(t('nav.favorites'))
  return [...new Set(parts)].join(' · ')
}

/** The smart albums, under the albums. Nothing when there are none: the filter bar is where one is made. */
export function SmartAlbumList({ albumName }: { albumName: (id: string) => string | null }) {
  const { t } = useTranslation()
  const { albums, status, reload } = useSmartAlbums()
  if (status === 'loading') return <Loading shape="rows" count={2} label={t('smart.loadingAll')} />
  if (status === 'failed') return <LoadFailed message={t('smart.loadFailed')} onRetry={reload} />
  if (albums.length === 0) return null
  return (
    <section className="smart-albums" aria-labelledby="smart-albums-title">
      <h2 id="smart-albums-title">{t('smart.title')}</h2>
      <ul>
        {albums.map((album) => (
          <li key={album.id}>
            <Link to={smartAlbumLink(album)}>
              <Icon name="smart" />
              <b>{album.name}</b>
              <span>{describe(album, t, albumName)}</span>
            </Link>
          </li>
        ))}
      </ul>
    </section>
  )
}
