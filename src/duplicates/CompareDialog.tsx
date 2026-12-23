import { useState, type CSSProperties, type KeyboardEvent, type MouseEvent } from 'react'
import { useTranslation } from 'react-i18next'
import type { Photo } from '../types'
import { Button } from '../ui/Button'
import { Dialog } from '../ui/Dialog'
import { Facts, KeepToggle } from './SimilarGroup'

type Props = {
  photos: Photo[]
  /** The photo on the left, which stays, and the one it is first compared with. */
  leftId: string
  rightId: string
  keep: ReadonlySet<string>
  onKeep: (id: string, keep: boolean) => void
  onClose: () => void
}

/**
 * Two photos of a group beside each other (one above the other on a narrow screen). The left one stays while Previous
 * and Next, or the arrow keys, go through the others. Zooming enlarges the same spot of both, to compare sharpness.
 */
export function CompareDialog({ photos, leftId, rightId, keep, onKeep, onClose }: Props) {
  const { t } = useTranslation()
  const [right, setRight] = useState(rightId)
  /** The enlarged spot, in percent of the picture; null when the whole picture shows. */
  const [zoom, setZoom] = useState<{ x: number; y: number } | null>(null)
  const others = photos.filter((p) => p.id !== leftId)
  const at = Math.max(0, others.findIndex((p) => p.id === right))
  const step = (by: number) => {
    const next = others[at + by]
    if (next) setRight(next.id)
  }
  const pair = [photos.find((p) => p.id === leftId), others[at]].filter((p): p is Photo => !!p)

  function spot(e: MouseEvent<HTMLElement>) {
    const box = e.currentTarget.getBoundingClientRect()
    return { x: ((e.clientX - box.left) / box.width) * 100, y: ((e.clientY - box.top) / box.height) * 100 }
  }

  function onKeyDown(e: KeyboardEvent) {
    if (e.key === 'ArrowLeft') step(-1)
    else if (e.key === 'ArrowRight') step(1)
    else return
    e.preventDefault()
  }

  return (
    <Dialog open onClose={onClose} labelledBy="compare-title" className="compare" onKeyDown={onKeyDown}>
      <div className="compare__bar">
        <h2 id="compare-title">{t('duplicates.compareTitle')}</h2>
        <Button aria-pressed={zoom !== null} onClick={() => setZoom(zoom ? null : { x: 50, y: 50 })}>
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
        {pair.map((photo) => (
          <figure key={photo.id} className="compare__side">
            {/* The Zoom button does the same from the keyboard. */}
            <div
              className={zoom ? 'compare__picture is-zoomed' : 'compare__picture'}
              style={zoom ? ({ '--x': `${zoom.x}%`, '--y': `${zoom.y}%` } as CSSProperties) : undefined}
              onClick={(e) => setZoom(zoom ? null : spot(e))}
              onMouseMove={(e) => zoom && setZoom(spot(e))}
            >
              <img src={photo.server?.previewUrl ?? photo.url} alt={photo.name} draggable={false} />
            </div>
            <figcaption>
              <Facts photo={photo} />
              <KeepToggle photo={photo} keep={keep.has(photo.id)} onKeep={onKeep} />
            </figcaption>
          </figure>
        ))}
      </div>
      <p className="compare__position" role="status">
        {t('duplicates.position', { at: at + 1, count: others.length })}
      </p>
    </Dialog>
  )
}
