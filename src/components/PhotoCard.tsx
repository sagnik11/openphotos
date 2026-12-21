import { useRef, type CSSProperties } from 'react'
import { useTranslation } from 'react-i18next'
import { useThumb } from '../grid/thumbLoader'
import { clickKind, type ClickKind } from '../selection/selection'
import { formatDate, formatDuration } from '../i18n/format'
import type { Photo, ServerMedia } from '../types'
import { Icon } from './Icon'
import { useLongPress } from './useLongPress'

export { LONG_PRESS_MS } from './useLongPress'

type Props = {
  photo: Photo
  index: number
  selected: boolean
  /** The grid's one tab stop (roving tabindex). */
  tabbable: boolean
  /** The picture was clicked or tapped. */
  onActivate: (photo: Photo, kind: ClickKind) => void
  /** The checkbox was clicked. */
  onCheck: (photo: Photo, kind: ClickKind) => void
  onLongPress: (photo: Photo) => void
  onFocusTile: (photo: Photo) => void
  /** Leave out to hide the favorite button (the album's photo picker). */
  onToggleFavorite?: (id: string) => void
  onRetry?: (id: string) => void
}

/** A server photo's picture: the placeholder at once, the thumbnail when its turn in the queue comes. */
function ServerThumb({ photo, media, state }: { photo: Photo; media: ServerMedia; state: string | null }) {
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
        <span>{state}</span>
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
  tabbable,
  onActivate,
  onCheck,
  onLongPress,
  onFocusTile,
  onToggleFavorite,
  onRetry,
}: Props) {
  const { t } = useTranslation()
  const media = photo.server
  const longPress = useLongPress(() => onLongPress(photo))
  // The tile's words, in the order they show; the tile's accessible name is all of them, so what a sighted user
  // reads on it is what a screen reader announces (and speech input can target it by any of it).
  const state =
    media && !media.thumbUrl
      ? media.status === 'pending'
        ? t('photo.processing')
        : media.status === 'failed'
          ? t('photo.failed')
          : t('photo.noPreview')
      : null
  const raw = media?.pair?.isRaw ? t('photo.raw') : null
  const video =
    media?.kind === 'video'
      ? media.videoStatus === 'pending'
        ? t('photo.videoProcessing')
        : media.durationMs
          ? formatDuration(media.durationMs)
          : t('photo.video')
      : null
  const failed = media?.status === 'failed'
  // A tile in the Trash says how long it stays; the others say when the photo was taken.
  const caption = failed
    ? null
    : media?.trash
      ? t('trash.daysLeft', { count: media.trash.daysRemaining })
      : media
        ? formatDate(photo.createdAt)
        : photo.album
  const label = [state, raw, video, photo.name, caption, failed && onRetry ? t('action.retry') : null, failed ? t('action.download') : null]
    .filter(Boolean)
    .join(' ')
  return (
    <div
      role="gridcell"
      aria-selected={selected}
      aria-label={label}
      tabIndex={tabbable ? 0 : -1}
      data-id={photo.id}
      data-index={index}
      className={selected ? 'photo-card selected' : 'photo-card'}
      style={{ '--delay': `${Math.min(index, 8) * 35}ms` } as CSSProperties}
      onFocus={() => onFocusTile(photo)}
      {...longPress}
    >
      {/* Not tab stops: the grid is one, and its keys open (Enter) and select (Space) the focused tile. */}
      <button
        className="photo-open"
        tabIndex={-1}
        onClick={(e) => onActivate(photo, clickKind(e))}
        aria-label={t('photo.open', { name: photo.name })}
      >
        {media ? (
          <ServerThumb photo={photo} media={media} state={state} />
        ) : (
          <img
            src={photo.url}
            alt={photo.name}
            loading={index > 7 ? 'lazy' : 'eager'}
          />
        )}
        {/* Spaces between the tile's words, which sit in separate boxes, so its text reads as words (the
            whitespace is not rendered: it sits between blocks, grid items and absolutely placed badges). */}
        {(raw || video) && ' '}
        {raw && (
          <span className="photo-badge photo-badge--end" title={media?.pair?.fileName}>
            {raw}
          </span>
        )}
        {video && (
          <span className="photo-badge">
            <Icon name="play" />
            {video}
          </span>
        )}
      </button>
      <button
        className="select-btn"
        role="checkbox"
        aria-checked={selected}
        tabIndex={-1}
        aria-label={t('photo.select', { name: photo.name })}
        onClick={(e) => onCheck(photo, clickKind(e))}
      >
        {selected && <Icon name="check" />}
      </button>
      {onToggleFavorite && (
        <button
          className={photo.favorite ? 'favorite-btn favored' : 'favorite-btn'}
          tabIndex={-1}
          aria-label={photo.favorite ? t('photo.removeFavorite') : t('photo.addFavorite')}
          onClick={() => onToggleFavorite(photo.id)}
        >
          <Icon name="heart" />
        </button>
      )}
      <div className="photo-meta">
        {' '}
        <b>{photo.name}</b>
        {' '}
        {/* One line either way, so every server tile has the same height (the grid windows by rows). */}
        {caption !== null && <span>{caption}</span>}
        {failed && media && (
          <span className="photo-actions">
            {onRetry && (
              <button type="button" className="text-btn" onClick={() => onRetry(photo.id)}>
                {t('action.retry')}
              </button>
            )}{' '}
            <a className="text-btn" href={media.downloadUrl} download>
              {t('action.download')}
            </a>
          </span>
        )}
      </div>
    </div>
  )
}
