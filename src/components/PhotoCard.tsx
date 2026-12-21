import { useRef, type CSSProperties } from 'react'
import { useTranslation } from 'react-i18next'
import { useThumb } from '../grid/thumbLoader'
import { formatDate, formatDuration } from '../i18n/format'
import type { Photo, ServerMedia } from '../types'
import { Icon } from './Icon'

type Props = {
  photo: Photo
  index: number
  selected: boolean
  onOpen: (photo: Photo) => void
  onToggleSelect: (id: string) => void
  onToggleFavorite: (id: string) => void
  onRetry?: (id: string) => void
}

/** A server photo's picture: the placeholder at once, the thumbnail when its turn in the queue comes. */
function ServerThumb({ photo, media }: { photo: Photo; media: ServerMedia }) {
  const { t } = useTranslation()
  const box = useRef<HTMLSpanElement>(null)
  const thumb = useThumb(photo.id, media.thumbUrl, box)
  const style: CSSProperties = {
    backgroundColor: media.color ?? undefined,
    backgroundImage: media.placeholder ? `url("${media.placeholder}")` : undefined,
  }
  if (!media.thumbUrl) {
    // Nothing to show yet (processing), nothing that can be shown (failed, unsupported).
    return (
      <span ref={box} className={`photo-tile-state is-${media.status}`}>
        <Icon name={media.kind === 'video' ? 'video' : 'photos'} />
        <span>
          {media.status === 'pending'
            ? t('photo.processing')
            : media.status === 'failed'
              ? t('photo.failed')
              : t('photo.noPreview')}
        </span>
      </span>
    )
  }
  return (
    <span ref={box} className="photo-thumb" style={style}>
      {thumb.src && (
        <img
          src={thumb.src}
          srcSet={media.thumbSrcSet ?? undefined}
          alt={photo.name}
          width={media.width ?? undefined}
          height={media.height ?? undefined}
          decoding="async"
          fetchPriority={thumb.priority}
          className={thumb.loaded ? 'is-loaded' : undefined}
          onLoad={thumb.onLoad}
          onError={thumb.onError}
        />
      )}
    </span>
  )
}

export function PhotoCard({
  photo,
  index,
  selected,
  onOpen,
  onToggleSelect,
  onToggleFavorite,
  onRetry,
}: Props) {
  const { t } = useTranslation()
  const media = photo.server
  return (
    <article
      className={selected ? 'photo-card selected' : 'photo-card'}
      style={{ '--delay': `${Math.min(index, 8) * 35}ms` } as CSSProperties}
    >
      <button
        className="photo-open"
        onClick={() => onOpen(photo)}
        aria-label={t('photo.open', { name: photo.name })}
      >
        {media ? (
          <ServerThumb photo={photo} media={media} />
        ) : (
          <img
            src={photo.url}
            alt={photo.name}
            loading={index > 7 ? 'lazy' : 'eager'}
          />
        )}
        {media?.pair?.isRaw && (
          <span className="photo-badge photo-badge--end" title={media.pair.fileName}>
            {t('photo.raw')}
          </span>
        )}
        {media?.kind === 'video' && (
          <span className="photo-badge">
            <Icon name="play" />
            {media.videoStatus === 'pending'
              ? t('photo.videoProcessing')
              : media.durationMs
                ? formatDuration(media.durationMs)
                : t('photo.video')}
          </span>
        )}
      </button>
      <button
        className="select-btn"
        aria-label={t('photo.select', { name: photo.name })}
        onClick={() => onToggleSelect(photo.id)}
      >
        {selected && <Icon name="check" />}
      </button>
      <button
        className={photo.favorite ? 'favorite-btn favored' : 'favorite-btn'}
        aria-label={photo.favorite ? t('photo.removeFavorite') : t('photo.addFavorite')}
        onClick={() => onToggleFavorite(photo.id)}
      >
        <Icon name="heart" />
      </button>
      <div className="photo-meta">
        <b>{photo.name}</b>
        {/* One line either way, so every server tile has the same height (the grid windows by rows). */}
        {media?.status !== 'failed' && <span>{media ? formatDate(photo.createdAt) : photo.album}</span>}
        {media?.status === 'failed' && (
          <span className="photo-actions">
            {onRetry && (
              <button type="button" className="text-btn" onClick={() => onRetry(photo.id)}>
                {t('action.retry')}
              </button>
            )}
            <a className="text-btn" href={media.downloadUrl} download>
              {t('action.download')}
            </a>
          </span>
        )}
      </div>
    </article>
  )
}
