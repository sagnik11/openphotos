import { useEffect, useRef, useState, type KeyboardEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { Icon } from '../components/Icon'
import { matchCommand } from '../keys/shortcuts'
import type { Photo } from '../types'
import { Button } from '../ui/Button'
import { cx } from '../ui/cx'
import { Dialog } from '../ui/Dialog'
import { VisuallyHidden } from '../ui/VisuallyHidden'
import ZoomStage, { type ZoomControls } from '../viewer/ZoomStage'
import type { Spot } from '../viewer/zoom'
import { fileName } from './review'
import { Facts, KeepToggle } from './SimilarGroup'
import '../components/Viewer.css'

type Props = {
  photos: Photo[]
  /** The photo that stays, and the one it is first compared with. */
  leftId: string
  rightId: string
  keep: ReadonlySet<string>
  onKeep: (id: string, keep: boolean) => void
  onClose: () => void
}

const longEdge = (p: Photo) => Math.max(p.server?.width ?? 0, p.server?.height ?? 0)
/** As in the viewer: twice its own size with tiles, which have every pixel, else its own size. */
const reachOf = (p: Photo) => longEdge(p) * (p.server?.tilesUrl ? 2 : 1)

/**
 * Two photos of a group beside each other (one above the other on a narrow screen). The left one stays while Previous
 * and Next, the arrow keys or the row of thumbnails go through the others; "Compare with this one" puts the better one in
 * its place, so a series of twelve is eleven looks. Both show the same spot equally large, whatever their sizes in
 * pixels, and the next photo opens there too. Sharpness needs the full resolution: a large photo comes in tiles.
 */
export function CompareDialog({ photos, leftId, rightId, keep, onKeep, onClose }: Props) {
  const { t } = useTranslation()
  const [left, setLeft] = useState(leftId)
  const [right, setRight] = useState(rightId)
  const [zoomed, setZoomed] = useState(false)
  /** What both show; null: the whole pictures. */
  const spot = useRef<Spot | null>(null)
  const leftStage = useRef<ZoomControls>(null)
  const rightStage = useRef<ZoomControls>(null)
  const strip = useRef<HTMLUListElement>(null)

  const others = photos.filter((p) => p.id !== left)
  const at = Math.max(0, others.findIndex((p) => p.id === right))
  const pair = [photos.find((p) => p.id === left), others[at]].filter((p): p is Photo => !!p)
  const reach = Math.max(...pair.map(reachOf))
  /** Zooms from the keys and the button go by the larger picture: full size is its full size. */
  const larger = () => (pair[1] && longEdge(pair[1]) > longEdge(pair[0]!) ? rightStage : leftStage).current

  const step = (by: number) => {
    const next = others[at + by]
    if (next) setRight(next.id)
  }
  function compareWith(photo: Photo) {
    const place = photos.indexOf(photo)
    setLeft(photo.id)
    setRight((photos[place + 1] ?? photos[place - 1])!.id)
  }
  function follow(next: Spot | null, other: ZoomControls | null) {
    spot.current = next
    setZoomed(next !== null)
    other?.show(next)
  }

  // The picture after this one is there when it is asked for.
  const ahead = others[at + 1]?.server?.previewUrl
  useEffect(() => {
    if (ahead) new Image().src = ahead
  }, [ahead])
  useEffect(() => {
    strip.current?.querySelector('[aria-current]')?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' })
  }, [right])

  function onKeyDown(e: KeyboardEvent) {
    if (e.altKey || e.ctrlKey || e.metaKey) return
    const stage = larger()
    const pan = (dx: number, dy: number) => stage?.pan(dx, dy) ?? false
    switch (matchCommand(e, ['pan', 'viewerStep', 'zoomIn', 'zoomOut', 'zoomFit', 'zoomActual'])) {
      case 'pan':
        if (e.key === 'ArrowUp') pan(0, 96)
        else if (e.key === 'ArrowDown') pan(0, -96)
        else if (!pan(e.key === 'ArrowLeft' ? 96 : -96, 0)) step(e.key === 'ArrowLeft' ? -1 : 1)
        break
      case 'viewerStep':
        step(e.key === 'ArrowLeft' ? -1 : 1)
        break
      case 'zoomIn':
        stage?.zoomIn()
        break
      case 'zoomOut':
        stage?.zoomOut()
        break
      case 'zoomFit':
        stage?.fit()
        break
      case 'zoomActual':
        stage?.actual()
        break
      default:
        return
    }
    e.preventDefault()
  }

  return (
    <Dialog open onClose={onClose} labelledBy="compare-title" className="compare" onKeyDown={onKeyDown}>
      <div className="compare__bar">
        <h2 id="compare-title">{t('duplicates.compareTitle')}</h2>
        <Button aria-pressed={zoomed} onClick={() => (zoomed ? larger()?.fit() : larger()?.closer())}>
          {t('duplicates.zoom')}
        </Button>
        {others.length > 1 && (
          <>
            <Button aria-disabled={at === 0} onClick={() => step(-1)}>
              {t('duplicates.previous')}
            </Button>
            <Button aria-disabled={at === others.length - 1} onClick={() => step(1)}>
              {t('duplicates.next')}
            </Button>
          </>
        )}
        <Button variant="primary" onClick={onClose}>
          {t('duplicates.done')}
        </Button>
      </div>
      <div className="compare__pair">
        {pair.map((photo, side) => {
          const s = photo.server
          const sources = [s?.previewUrl, s?.thumbMediumUrl, s?.thumbUrl].filter((url): url is string => !!url)
          const other = side === 0 ? rightStage : leftStage
          return (
            <figure key={photo.id} className="compare__side">
              <div className="compare__picture">
                <ZoomStage
                  bare
                  controls={side === 0 ? leftStage : rightStage}
                  sources={sources.length ? sources : [photo.url]}
                  alt={photo.name}
                  size={s?.width && s.height ? { width: s.width, height: s.height } : null}
                  placeholder={s?.placeholder ?? null}
                  tilesUrl={s?.tilesUrl ?? null}
                  reach={reach}
                  startAt={() => spot.current}
                  onSpot={(next) => follow(next, other.current)}
                />
              </div>
              <figcaption>
                <Facts photo={photo} />
                <KeepToggle photo={photo} keep={keep.has(photo.id)} onKeep={onKeep} />
                {side === 1 && others.length > 1 && (
                  <Button onClick={() => compareWith(photo)}>
                    {t('duplicates.compareWith')}
                  </Button>
                )}
              </figcaption>
            </figure>
          )
        })}
      </div>
      {others.length > 1 && (
        <ul className="compare__strip" ref={strip} aria-label={t('duplicates.strip')}>
          {photos.map((photo) => (
            <li key={photo.id}>
              <button
                type="button"
                className={cx('compare__thumb', photo.id === left && 'is-left')}
                aria-current={photo.id === pair[1]?.id ? 'true' : undefined}
                aria-disabled={photo.id === left}
                onClick={() => photo.id !== left && setRight(photo.id)}
              >
                <img src={photo.server?.thumbUrl ?? photo.url} alt="" loading="lazy" draggable={false} />
                <VisuallyHidden>
                  {photo.id === left ? t('duplicates.stays', { name: fileName(photo) }) : t('duplicates.show', { name: fileName(photo) })}
                </VisuallyHidden>
                {keep.has(photo.id) && (
                  <span className="compare__kept">
                    <Icon name="check" />
                    <VisuallyHidden>{t('duplicates.isKept')}</VisuallyHidden>
                  </span>
                )}
              </button>
            </li>
          ))}
        </ul>
      )}
      <p className="compare__position" role="status">
        {t('duplicates.position', { at: at + 1, count: others.length })}
      </p>
    </Dialog>
  )
}
