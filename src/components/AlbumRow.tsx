import { useState } from 'react'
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

/** An album's cover; the album icon when it has none, or when the picture did not arrive. */
export function AlbumCover({ url }: { url: string | null | undefined }) {
  const [failed, setFailed] = useState<string | null>(null)
  return (
    <span className="album-card__cover">
      {url && failed !== url ? <img src={url} alt="" loading="lazy" decoding="async" onError={() => setFailed(url)} /> : <Icon name="album" />}
    </span>
  )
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
              <AlbumCover url={album.coverUrl} />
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
