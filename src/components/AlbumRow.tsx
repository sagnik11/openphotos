import { useTranslation } from 'react-i18next'
import { Link } from 'react-router'
import { useQuerySearch } from '../hooks/useQuerySearch'
import type { AlbumSummary } from '../types'
import { Icon } from './Icon'

type Props = {
  albums: AlbumSummary[]
  /** Server albums: a card with the cover picture, the title and the photo count. */
  detailed?: boolean
}

export function AlbumRow({ albums, detailed = false }: Props) {
  const search = useQuerySearch()
  const { t } = useTranslation()
  if (detailed) {
    return (
      <ul className="album-cards">
        {albums.map((album) => (
          <li key={album.id}>
            <Link to={{ pathname: `/albums/${encodeURIComponent(album.id)}`, search }} className="album-card">
              <span className="album-card__cover">
                {album.coverUrl ? <img src={album.coverUrl} alt="" loading="lazy" decoding="async" /> : <Icon name="album" />}
              </span>
              <b>{album.name}</b>
              <span className="album-card__count">{t('library.photoCount', { count: album.count })}</span>
            </Link>
          </li>
        ))}
      </ul>
    )
  }
  return (
    <div className="album-row">
      {albums.map((album) => (
        <Link
          key={album.id}
          to={{ pathname: `/albums/${encodeURIComponent(album.id)}`, search }}
          className={album.coverUrl ? 'has-cover' : undefined}
          style={album.coverUrl ? { backgroundImage: `url("${album.coverUrl}")` } : undefined}
        >
          <span>{album.count}</span>
          <b>{album.name}</b>
        </Link>
      ))}
    </div>
  )
}
