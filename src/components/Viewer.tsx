import { useTranslation } from 'react-i18next'
import { formatDate } from '../i18n/format'
import type { Photo } from '../types'
import { Button } from '../ui/Button'
import { Dialog } from '../ui/Dialog'
import { Icon } from './Icon'

type Props = {
  photo: Photo
  /** Navigation is bounded: there is no wraparound, so the buttons disable at the ends. */
  hasPrev: boolean
  hasNext: boolean
  onPrev: () => void
  onNext: () => void
  onFirst: () => void
  onLast: () => void
  onClose: () => void
  onFavorite: (id: string) => void
  onShare: (photo: Photo) => void
  onRemove: (ids: string[]) => void
}

export function Viewer({
  photo,
  hasPrev,
  hasNext,
  onPrev,
  onNext,
  onFirst,
  onLast,
  onClose,
  onFavorite,
  onShare,
  onRemove,
}: Props) {
  const { t } = useTranslation()
  function onKeyDown(e: React.KeyboardEvent) {
    if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return
    const actions: Record<string, () => void> = {
      Escape: onClose,
      ArrowLeft: onPrev,
      ArrowRight: onNext,
      Home: onFirst,
      End: onLast,
    }
    const action = actions[e.key]
    if (!action) return
    e.preventDefault()
    action()
  }

  return (
    <Dialog
      open
      surface="none"
      className="lightbox"
      label={photo.name}
      onClose={onClose}
      onKeyDown={onKeyDown}
    >
      <div className="lightbox-card">
        <img src={photo.url} alt={photo.name} />
        <div className="lightbox-info">
          <div>
            <h2>{photo.name}</h2>
            <p>{t('viewer.meta', { album: photo.album, date: formatDate(photo.createdAt) })}</p>
          </div>
          <div className="lightbox-actions">
            <Button
              iconOnly
              aria-label={t('viewer.previous')}
              aria-disabled={!hasPrev}
              onClick={() => hasPrev && onPrev()}
            >
              <Icon name="prev" />
            </Button>
            <Button
              iconOnly
              aria-label={t('viewer.next')}
              aria-disabled={!hasNext}
              onClick={() => hasNext && onNext()}
            >
              <Icon name="next" />
            </Button>
            <Button aria-pressed={photo.favorite} onClick={() => onFavorite(photo.id)}>
              <Icon name="heart" />
              {t('action.favorite')}
            </Button>
            <Button onClick={() => onShare(photo)}>
              <Icon name="share" />
              {t('action.share')}
            </Button>
            <Button onClick={() => onRemove([photo.id])}>
              <Icon name="trash" />
              {t('action.remove')}
            </Button>
            <Button iconOnly aria-label={t('viewer.close')} onClick={onClose}>
              <Icon name="close" />
            </Button>
          </div>
        </div>
      </div>
    </Dialog>
  )
}
