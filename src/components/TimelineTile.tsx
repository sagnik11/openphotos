import { memo, useRef, type CSSProperties } from 'react'
import { useTranslation } from 'react-i18next'
import { pickThumb } from '../grid/pickThumb'
import { useThumb } from '../grid/thumbLoader'
import { formatDuration, formatList } from '../i18n/format'
import { clickKind, type ClickKind } from '../selection/selection'
import { mediaUrl } from '../store/rows'
import { colorOf, FLAG_FAVORITE, FLAG_FOREIGN, FLAG_PAIR, FLAG_RAW, FLAG_VIDEO, previewOf } from '../timeline/format'
import type { Photo, ServerMedia } from '../types'
import { cx } from '../ui/cx'
import { Icon } from './Icon'
import { useLongPress } from './useLongPress'

/** What a tile does; one stable object per timeline, so tiles re-render only when their own props change. */
export type TileActions = {
  activate: (id: string, kind: ClickKind) => void
  check: (id: string, kind: ClickKind) => void
  longPress: (id: string) => void
  focus: (id: string) => void
  favorite?: (id: string) => void
  retry?: (id: string) => void
  /** The list view's camera cell. */
  filterCamera?: (model: string) => void
}

type Props = {
  id: string
  /** Position in the timeline (`data-index`). */
  index: number
  x: number
  width: number
  height: number
  /** A bento tile: a crop, with a caption on hover and focus. */
  bento?: boolean
  /** From the index: dominant colour (RGB565), flags, video length. */
  color: number
  flags: number
  durationMs: number
  /** The capture date, formatted (the tile's name until its row arrives). */
  date: string
  /** The full row, once fetched; until then the tile is its colour. */
  photo: Photo | undefined
  selected: boolean
  tabbable: boolean
  /** The user may favorite their own photos here (not in an album shared with them). */
  canFavorite: boolean
  /** The tile can be dragged (onto an album, or to another place in album order). */
  draggable?: boolean
  actions: TileActions
}

function Thumb({ photo, media, width, height, label }: { photo: Photo; media: ServerMedia; width: number; height: number; label: string }) {
  const box = useRef<HTMLSpanElement>(null)
  const { src, srcSet } = pickThumb(media, width, height)
  const thumb = useThumb(photo.id, src, box)
  const placeholder = media.placeholder
  const style: CSSProperties | undefined = placeholder ? { backgroundImage: `url("${placeholder}")` } : undefined
  return (
    <span ref={box} className="photo-thumb timeline-thumb" style={style}>
      {thumb.src && (
        <img
          src={thumb.src}
          srcSet={srcSet ?? undefined}
          alt={label}
          decoding="async"
          draggable={false}
          fetchPriority={thumb.priority}
          className={thumb.loaded ? 'is-loaded' : undefined}
          onLoad={thumb.onLoad}
          onError={thumb.onError}
        />
      )}
    </span>
  )
}

/**
 * One tile of the justified timeline: absolutely placed in its row, the index's colour at once, the ThumbHash and the
 * thumbnail once the row is fetched (the thumbnail through the grid's queue). Badges come from the index (video
 * length, RAW), so they show before the row does.
 */
export const TimelineTile = memo(function TimelineTile({
  id,
  index,
  x,
  width,
  height,
  bento = false,
  color,
  flags,
  durationMs,
  date,
  photo,
  selected,
  tabbable,
  canFavorite,
  draggable,
  actions,
}: Props) {
  const { t } = useTranslation()
  const longPress = useLongPress(() => actions.longPress(id))
  const media = photo?.server
  const status = media?.status ?? previewOf(flags)
  // Nothing to show yet (processing), or nothing that can be shown (failed, unsupported): say so on the tile.
  const noThumb = media ? !media.thumbUrl : status !== 'ready'
  const state = noThumb ? (status === 'pending' ? t('photo.processing') : status === 'failed' ? t('photo.failed') : t('photo.noPreview')) : null
  const isVideo = media ? media.kind === 'video' : (flags & FLAG_VIDEO) !== 0
  const length = media?.durationMs ?? durationMs
  const video = isVideo ? (media?.videoStatus === 'pending' ? t('photo.videoProcessing') : length ? formatDuration(length) : t('photo.video')) : null
  const isRaw = media ? !!media.pair?.isRaw || media.isRaw : (flags & (FLAG_PAIR | FLAG_RAW)) !== 0
  const raw = isRaw ? t('photo.raw') : null
  const failed = status === 'failed'
  const name = photo?.name ?? null
  const label = [state, raw, video, name ?? date, name ? date : null, failed && actions.retry ? t('action.retry') : null, failed ? t('action.download') : null]
    .filter(Boolean)
    .join(' ')
  const own = (flags & FLAG_FOREIGN) === 0
  const favorite = photo ? photo.favorite : (flags & FLAG_FAVORITE) !== 0
  const background = media?.color ?? colorOf(color) ?? undefined
  const downloadUrl = media?.downloadUrl ?? `${mediaUrl(id, 'original')}?download=1`
  // Panoramas wider than 3:1 are shown whole on their colour rather than cropped to a sliver (04 section 3.4).
  const letterbox = bento && !!media?.width && !!media.height && media.width > 3 * media.height
  return (
    <div
      role="gridcell"
      draggable={draggable}
      aria-selected={selected}
      aria-label={label}
      tabIndex={tabbable ? 0 : -1}
      data-id={id}
      data-index={index}
      className={cx('photo-card timeline-tile', selected && 'selected', !photo && 'is-placeholder', letterbox && 'is-letterbox')}
      style={{ transform: `translateX(${x}px)`, width, height, backgroundColor: background }}
      onFocus={() => actions.focus(id)}
      {...longPress}
    >
      {/* Not tab stops: the grid is one, and its keys open (Enter) and select (Space) the focused tile. */}
      <button
        className="photo-open"
        tabIndex={-1}
        onClick={(e) => actions.activate(id, clickKind(e))}
        // The badges' text (a video's length, RAW) is part of the name, so the visible text is in it (WCAG 2.5.3).
        aria-label={formatList([t('photo.open', { name: name ?? date }), ...(video ? [video] : []), ...(raw ? [raw] : [])])}
      >
        {photo && media && !noThumb ? (
          <Thumb photo={photo} media={media} width={width} height={height} label={photo.name} />
        ) : state ? (
          <span className={`photo-tile-state timeline-state is-${status}`}>
            {height >= 90 && <Icon name={isVideo ? 'video' : 'photos'} />}
            <span>{state}</span>
          </span>
        ) : null}
        {bento && (
          <span className="bento-caption" aria-hidden="true">
            {date}
          </span>
        )}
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
        aria-label={t('photo.select', { name: name ?? date })}
        onClick={(e) => actions.check(id, clickKind(e))}
      >
        {selected && <Icon name="check" />}
      </button>
      {canFavorite && own && actions.favorite && (
        <button
          className={favorite ? 'favorite-btn favored' : 'favorite-btn'}
          tabIndex={-1}
          aria-label={favorite ? t('photo.removeFavorite') : t('photo.addFavorite')}
          onClick={() => actions.favorite?.(id)}
        >
          <Icon name="heart" />
        </button>
      )}
      {failed && (
        <span className="photo-actions timeline-actions">
          {actions.retry && own && (
            <button type="button" className="text-btn" onClick={() => actions.retry?.(id)}>
              {t('action.retry')}
            </button>
          )}{' '}
          <a className="text-btn" href={downloadUrl} download>
            {t('action.download')}
          </a>
        </span>
      )}
    </div>
  )
})
