import { memo, useRef, type PointerEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { formatWallClock } from '../dates/format'
import { fileTypeLabel, type SortKey } from '../filters/model'
import { useThumb } from '../grid/thumbLoader'
import { formatDate, formatDuration, formatNumber } from '../i18n/format'
import { clickKind } from '../selection/selection'
import { mediaUrl } from '../store/rows'
import { colorOf, FLAG_FAVORITE, FLAG_FOREIGN, FLAG_VIDEO, previewOf } from '../timeline/format'
import type { Photo, ServerMedia } from '../types'
import { formatBytes } from '../upload/format'
import { cx } from '../ui/cx'
import { Icon } from './Icon'
import { ariaSort, cameraLabel, clampWidth, COLUMN_SORT, widthOf, type ColumnKey, type DataColumn, type ListPrefs } from './listColumns'
import type { TileActions } from './TimelineTile'
import { useLongPress } from './useLongPress'
import './ListView.css'

export type ListConfig = {
  prefs: ListPrefs
  onPrefs: (change: (prefs: ListPrefs) => ListPrefs) => void
  sort: SortKey
  onSort: (sort: SortKey) => void
  /** A camera in a cell was chosen: add it to the filters. */
  onFilterCamera: (model: string) => void
  /** Several people add photos here: offer "Added by". */
  shared: boolean
}

type HeaderProps = {
  columns: readonly ColumnKey[]
  prefs: ListPrefs
  onPrefs: ListConfig['onPrefs']
  sort: SortKey
  onSort: ListConfig['onSort']
  /** The header cell that is the grid's tab stop, if the header is. */
  focused: ColumnKey | null
  /** Every item is selected, some are, or none. */
  selected: 'all' | 'some' | 'none'
  onSelectAll: () => void
  height: number
}

/**
 * The sticky column headers: a checkbox for everything, then the columns. A sortable one is a button (Enter on the
 * focused header does the same) with `aria-sort` while it orders the list; every one but the checkbox has a handle
 * on its edge to resize it (Alt with left or right on the focused header from the keyboard).
 */
export function ListHeader({ columns, prefs, onPrefs, sort, onSort, focused, selected, onSelectAll, height }: HeaderProps) {
  const { t } = useTranslation()
  return (
    <div role="row" className="list-header" aria-rowindex={1} style={{ height }}>
      {columns.map((column, i) => (
        <div
          key={column}
          role="columnheader"
          aria-colindex={i + 1}
          aria-sort={ariaSort(column, sort)}
          className={cx('list-cell', `list-cell--${column}`)}
          data-col={column}
          tabIndex={focused === column ? 0 : -1}
        >
          {column === 'select' ? (
            <button
              type="button"
              role="checkbox"
              tabIndex={-1}
              aria-checked={selected === 'all' ? true : selected === 'some' ? 'mixed' : false}
              aria-label={t('list.selectAll')}
              className={cx('list-check', selected !== 'none' && 'is-checked')}
              onClick={onSelectAll}
            >
              {selected === 'all' ? <Icon name="check" /> : selected === 'some' ? <span aria-hidden="true">–</span> : null}
            </button>
          ) : (
            <>
              {COLUMN_SORT[column] ? (
                <button type="button" tabIndex={-1} className="list-sort" onClick={() => onSort(sort === COLUMN_SORT[column]![0] ? COLUMN_SORT[column]![1] : COLUMN_SORT[column]![0])}>
                  <span>{t(`list.column.${column}`)}</span>
                  {ariaSort(column, sort) && <Icon name={ariaSort(column, sort) === 'ascending' ? 'chevron-up' : 'chevron-down'} />}
                </button>
              ) : (
                <span className="list-header__label">{t(`list.column.${column}`)}</span>
              )}
              <Resizer column={column as 'name' | DataColumn} prefs={prefs} onPrefs={onPrefs} />
            </>
          )}
        </div>
      ))}
    </div>
  )
}

/** The drag handle on a header's edge (pointer only: the keyboard resizes the focused header with Alt+arrows). */
function Resizer({ column, prefs, onPrefs }: { column: 'name' | DataColumn; prefs: ListPrefs; onPrefs: ListConfig['onPrefs'] }) {
  const start = useRef<{ x: number; width: number } | null>(null)
  const move = (e: PointerEvent<HTMLSpanElement>) => {
    const from = start.current
    if (!from) return
    const width = clampWidth(from.width + e.clientX - from.x)
    onPrefs((p) => ({ ...p, widths: { ...p.widths, [column]: width } }))
  }
  return (
    <span
      className="list-resizer"
      aria-hidden="true"
      onPointerDown={(e) => {
        e.preventDefault()
        e.stopPropagation()
        // The flexible name column is measured: it may be wider than its minimum.
        const width = e.currentTarget.parentElement?.getBoundingClientRect().width || widthOf(prefs, column)
        start.current = { x: e.clientX, width }
        e.currentTarget.setPointerCapture?.(e.pointerId)
      }}
      onPointerMove={move}
      onPointerUp={() => (start.current = null)}
      onPointerCancel={() => (start.current = null)}
    />
  )
}

function RowThumb({ id, media }: { id: string; media: ServerMedia }) {
  const box = useRef<HTMLSpanElement>(null)
  // The smallest size there is (short edge 200): a 40 px picture needs no more, on any screen.
  const thumb = useThumb(id, media.thumbUrl, box)
  const placeholder = media.placeholder
  return (
    <span ref={box} className="list-thumb__box" style={placeholder ? { backgroundImage: `url("${placeholder}")` } : undefined}>
      {thumb.src && (
        <img
          src={thumb.src}
          alt=""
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

type RowProps = {
  id: string
  index: number
  top: number
  height: number
  columns: readonly ColumnKey[]
  color: number
  flags: number
  durationMs: number
  /** The index's date, shown until the row arrives. */
  date: string
  photo: Photo | undefined
  /** The row could not be fetched. */
  rowFailed?: boolean
  selected: boolean
  /** The cell of this row that is the grid's tab stop. */
  focused: ColumnKey | null
  canFavorite: boolean
  draggable?: boolean
  actions: TileActions
  onFilterCamera: (model: string) => void
}

/** One item of the list: a `row` named by the file name and date, with a cell per column. */
export const ListRow = memo(function ListRow({
  id,
  index,
  top,
  height,
  columns,
  color,
  flags,
  durationMs,
  date,
  photo,
  rowFailed = false,
  selected,
  focused,
  canFavorite,
  draggable,
  actions,
  onFilterCamera,
}: RowProps) {
  const { t } = useTranslation()
  const longPress = useLongPress(() => actions.longPress(id))
  const media = photo?.server
  const status = media?.status ?? previewOf(flags)
  const state = status === 'pending' ? t('photo.processing') : status === 'failed' ? t('photo.failed') : status === 'unsupported' ? media?.error === 'too_large' ? t('photo.tooLarge') : t('photo.noPreview') : null
  const isVideo = media ? media.kind === 'video' : (flags & FLAG_VIDEO) !== 0
  const length = media?.durationMs ?? durationMs
  const name = media?.fileName ?? photo?.name ?? date
  const taken = media ? (media.takenAt.local ? formatWallClock(media.takenAt.local) : '') : date
  const own = (flags & FLAG_FOREIGN) === 0
  const favorite = photo ? photo.favorite : (flags & FLAG_FAVORITE) !== 0

  const content = (column: DataColumn) => {
    if (column === 'length') return isVideo && length ? formatDuration(length) : null
    if (!media) return null
    switch (column) {
      case 'date':
        return taken
      case 'type': {
        const own = media.isRaw ? `${t('photo.raw')} ${fileTypeLabel(media.mime)}` : fileTypeLabel(media.mime)
        return media.pair ? `${own} + ${media.pair.isRaw ? t('photo.raw') : fileTypeLabel(media.pair.mime)}` : own
      }
      case 'size':
        return media.bytes ? formatBytes(media.bytes) : null
      case 'dimensions':
        return media.width && media.height ? `${formatNumber(media.width, { useGrouping: false })} × ${formatNumber(media.height, { useGrouping: false })}` : null
      case 'camera': {
        const label = cameraLabel(media.cameraMake, media.cameraModel)
        if (!label || !media.cameraModel) return label || null
        const model = media.cameraModel
        return (
          <button
            type="button"
            tabIndex={-1}
            className="list-link"
            title={t('list.filterCamera', { camera: label })}
            onClick={(e) => {
              e.stopPropagation()
              onFilterCamera(model)
            }}
          >
            {label}
          </button>
        )
      }
      case 'uploaded':
        return media.uploadedAt ? formatDate(new Date(media.uploadedAt), { dateStyle: 'medium', timeStyle: 'short' }) : null
      case 'addedBy':
        return media.ownerName === null ? t('list.you') : media.ownerName || t('filters.unknownPerson')
    }
  }

  return (
    <div
      role="row"
      draggable={draggable}
      aria-rowindex={index + 2}
      aria-selected={selected}
      aria-label={taken && media ? t('list.rowName', { name, date: taken }) : name}
      data-id={id}
      data-index={index}
      className={cx('list-row', selected && 'selected')}
      style={{ transform: `translateY(${top}px)`, height }}
      onClick={(e) => actions.activate(id, clickKind(e))}
      onFocus={() => actions.focus(id)}
      {...longPress}
    >
      {columns.map((column, i) => (
        <div
          key={column}
          role="gridcell"
          aria-colindex={i + 1}
          className={cx('list-cell', `list-cell--${column}`)}
          data-col={column}
          tabIndex={focused === column ? 0 : -1}
        >
          {column === 'select' ? (
            <button
              type="button"
              role="checkbox"
              tabIndex={-1}
              aria-checked={selected}
              aria-label={t('photo.select', { name })}
              className={cx('list-check', selected && 'is-checked')}
              onClick={(e) => {
                e.stopPropagation()
                actions.check(id, clickKind(e))
              }}
            >
              {selected && <Icon name="check" />}
            </button>
          ) : column === 'name' ? (
            <>
              <span className="list-thumb" style={{ backgroundColor: media?.color ?? colorOf(color) ?? undefined }}>
                {media?.thumbUrl ? <RowThumb id={id} media={media} /> : <Icon name={isVideo ? 'video' : 'photos'} />}
              </span>
              {/* The row's click handler opens (or selects): the button is what assistive technology activates. */}
              <button type="button" tabIndex={-1} className="list-name" aria-label={t('photo.open', { name })}>
                {name}
              </button>
              {state && <span className={`list-state is-${status}`} title={state}>{state}</span>}
              {rowFailed && !photo && (
                <>
                  <span className="list-state">{t('photo.loadFailed')}</span>
                  <span className="list-actions" onClick={(e) => e.stopPropagation()}>
                    <button type="button" className="text-btn" onClick={() => actions.reload?.()}>
                      {t('error.retry')}
                    </button>
                  </span>
                </>
              )}
              {status === 'failed' && (
                <span className="list-actions" onClick={(e) => e.stopPropagation()}>
                  {actions.retry && own && (
                    <button type="button" className="text-btn" onClick={() => actions.retry?.(id)}>
                      {t('action.retry')}
                    </button>
                  )}
                  <a className="text-btn" href={media?.downloadUrl ?? `${mediaUrl(id, 'original')}?download=1`} download>
                    {t('action.download')}
                  </a>
                </span>
              )}
              {canFavorite && own && actions.favorite ? (
                <button
                  type="button"
                  tabIndex={-1}
                  className={cx('list-favorite', favorite && 'favored')}
                  aria-label={favorite ? t('photo.removeFavorite') : t('photo.addFavorite')}
                  onClick={(e) => {
                    e.stopPropagation()
                    actions.favorite?.(id)
                  }}
                >
                  <Icon name="heart" />
                </button>
              ) : (
                favorite && (
                  <span className="list-favorite favored" role="img" aria-label={t('nav.favorites')}>
                    <Icon name="heart" />
                  </span>
                )
              )}
            </>
          ) : (
            content(column)
          )}
        </div>
      ))}
    </div>
  )
})
