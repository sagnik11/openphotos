import { useRef, useState, type CSSProperties, type KeyboardEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { Icon } from '../components/Icon'
import { ThumbLoaderProvider, useThumb, useThumbLoader } from '../grid/thumbLoader'
import { formatDate } from '../i18n/format'
import type { Photo } from '../types'
import { cx } from '../ui/cx'

function StripThumb({ photo }: { photo: Photo }) {
  const box = useRef<HTMLSpanElement>(null)
  const media = photo.server
  const thumb = useThumb(photo.id, media?.thumbUrl ?? null, box)
  const style: CSSProperties = {
    backgroundColor: media?.color ?? undefined,
    backgroundImage: media?.placeholder ? `url("${media.placeholder}")` : undefined,
  }
  return (
    <span ref={box} className={cx('map-strip__thumb', media?.thumbUrl && !thumb.loaded && !thumb.failed && 'is-loading')} style={style}>
      {(thumb.failed || !media?.thumbUrl) && <Icon name={thumb.failed ? 'warning' : 'photos'} />}
      {thumb.src && (
        <img
          src={thumb.src}
          alt=""
          decoding="async"
          className={thumb.loaded ? 'is-loaded' : undefined}
          onLoad={thumb.onLoad}
          onError={thumb.onError}
        />
      )}
    </span>
  )
}

type Props = {
  photos: readonly Photo[]
  /** The list's accessible name. */
  label: string
  onOpen: (photo: Photo) => void
}

/**
 * The photos in view as a compact grid of square thumbnails (the map's accessible list). One tab stop: arrows, Home
 * and End move between photos, Enter or Space opens one. Thumbnails load near the viewport through the grid's queue.
 */
export function PhotoStrip({ photos, label, onOpen }: Props) {
  const { t } = useTranslation()
  const loader = useThumbLoader()
  const list = useRef<HTMLUListElement>(null)
  const [focusId, setFocusId] = useState<string | null>(null)
  const tabStop = focusId !== null && photos.some((p) => p.id === focusId) ? focusId : (photos[0]?.id ?? null)

  function onKeyDown(e: KeyboardEvent<HTMLUListElement>) {
    const keys: Record<string, number> = { ArrowLeft: -1, ArrowUp: -1, ArrowRight: 1, ArrowDown: 1 }
    const at = photos.findIndex((p) => p.id === tabStop)
    let to: number
    if (e.key in keys) to = at + keys[e.key]!
    else if (e.key === 'Home') to = 0
    else if (e.key === 'End') to = photos.length - 1
    else return
    e.preventDefault()
    const target = photos[Math.max(0, Math.min(photos.length - 1, to))]
    if (!target) return
    setFocusId(target.id)
    list.current?.querySelector<HTMLButtonElement>(`[data-id="${CSS.escape(target.id)}"]`)?.focus()
  }

  return (
    <ThumbLoaderProvider value={loader}>
      <ul ref={list} role="list" className="map-strip" aria-label={label} onKeyDown={onKeyDown}>
        {photos.map((photo) => (
          <li key={photo.id}>
            <button
              type="button"
              className="map-strip__item"
              data-id={photo.id}
              tabIndex={photo.id === tabStop ? 0 : -1}
              aria-label={t('map.openPhoto', { name: photo.name, date: formatDate(photo.createdAt) })}
              onFocus={() => setFocusId(photo.id)}
              onClick={() => onOpen(photo)}
            >
              <StripThumb photo={photo} />
            </button>
          </li>
        ))}
      </ul>
    </ThumbLoaderProvider>
  )
}
