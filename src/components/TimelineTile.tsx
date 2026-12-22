import { memo, useRef, type CSSProperties, type Ref } from 'react'
import { useTranslation } from 'react-i18next'
import { pickThumb } from '../grid/pickThumb'
import { useThumb, type ThumbState } from '../grid/thumbLoader'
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
  /** Asks again for the rows that did not arrive. */
  reload?: () => void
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
  /** The row could not be fetched. */
  rowFailed?: boolean
  selected: boolean
  tabbable: boolean
  /** The user may favorite their own photos here (not in an album shared with them). */
  canFavorite: boolean
  /** The tile can be dragged (onto an album, or to another place in album order). */
  draggable?: boolean
  actions: TileActions
}

/** Below this width the select and favorite buttons would touch. */
const NARROW = 80

function Thumb({ box, thumb, srcSet, media, label }: { box: Ref<HTMLSpanElement>; thumb: ThumbState; srcSet: string | null; media: ServerMedia; label: string }) {
  const placeholder = media.placeholder
  const style: CSSProperties | undefined = placeholder ? { backgroundImage: `url("${placeholder}")` } : undefined
  return (
    <span ref={box} className={cx('photo-thumb timeline-thumb', !thumb.loaded && !thumb.failed && 'is-loading')} style={style}>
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
  rowFailed = false,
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
  const box = useRef<HTMLSpanElement>(null)
  const picked = media && !noThumb ? pickThumb(media, width, height) : null
  const thumb = useThumb(id, picked?.src ?? null, box)
  // The picture (or the row that names it) exists on the server but did not arrive: asking again may help.
  const broken = photo ? thumb.failed : rowFailed && !noThumb
  const loading = !noThumb && !broken && !thumb.loaded
  const state = broken
    ? t('photo.loadFailed')
    : noThumb
      ? status === 'pending'
        ? t('photo.processing')
        : status === 'failed'
          ? t('photo.failed')
          : media?.error === 'too_large' ? t('photo.tooLarge') : t('photo.noPreview')
      : null
  const isVideo = media ? media.kind === 'video' : (flags & FLAG_VIDEO) !== 0
  const length = media?.durationMs ?? durationMs
  const video = isVideo ? (media?.videoStatus === 'pending' ? t('photo.videoProcessing') : length ? formatDuration(length) : t('photo.video')) : null
  const isRaw = media ? !!media.pair?.isRaw || media.isRaw : (flags & (FLAG_PAIR | FLAG_RAW)) !== 0
  const raw = isRaw ? t('photo.raw') : null
  const failed = status === 'failed'
  const name = photo?.name ?? null
  // What it is, then the words on the tile in the order they show, so they are in its name as one phrase.
  const label = [name ?? date, name ? date : null, state, raw, video, broken ? t('error.retry') : null, failed && actions.retry ? t('action.retry') : null, failed ? t('action.download') : null]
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
      aria-description={loading ? t('photo.loading') : undefined}
      tabIndex={tabbable ? 0 : -1}
      data-id={id}
      data-index={index}
      className={cx('photo-card timeline-tile', selected && 'selected', !photo && 'is-placeholder', !photo && loading && 'is-loading', width < NARROW && 'is-narrow', letterbox && 'is-letterbox')}
      style={{ transform: `translateX(${x}px)`, width, height, backgroundColor: background }}
      onFocus={() => actions.focus(id)}
      {...longPress}
    >
      {/* Not tab stops: the grid is one, and its keys open (Enter) and select (Space) the focused tile. */}
      <button
        className="photo-open"
        tabIndex={-1}
        onClick={(e) => actions.activate(id, clickKind(e))}
        // The words on it (a state, Bento's date on hover, RAW, a video's length) are part of the name, so the visible text is in it (WCAG 2.5.3).
        aria-label={formatList([t('photo.open', { name: name ?? date }), state, bento && name ? date : null, raw, video].filter((part) => part !== null))}
      >
        {photo && media && picked && !broken && <Thumb box={box} thumb={thumb} srcSet={picked.srcSet} media={media} label={photo.name} />}
        {state && (
          <span className={`photo-tile-state timeline-state is-${broken ? 'broken' : status}`}>
            {/* No spinner while processing: there may be a screenful of these, and the line above the list has one. */}
            {height >= 90 && (broken || status !== 'pending') && <Icon name={broken ? 'warning' : isVideo ? 'video' : 'photos'} />}
            <span>{state}</span>
          </span>
        )}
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
      {/* A space, as in PhotoCard: the tile's words sit in separate boxes. */}
      {broken && ' '}
      {broken && (
        <span className="photo-actions timeline-actions">
          <button type="button" className="text-btn" onClick={() => (photo ? thumb.retry() : actions.reload?.())}>
            {t('error.retry')}
          </button>
        </span>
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
