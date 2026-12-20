import { useEffect, useRef } from 'react'
import { useTranslation } from 'react-i18next'
import { formatDate } from '../i18n/format'
import type { Photo } from '../types'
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
  const ref = useRef<HTMLDialogElement>(null)
  const closeRef = useRef(onClose)
  useEffect(() => {
    closeRef.current = onClose
  })

  // showModal() gives the browser's focus trap, inert background and top layer.
  useEffect(() => {
    const dialog = ref.current
    if (!dialog) return
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const sync = () => closeRef.current()
    dialog.addEventListener('close', sync)
    dialog.addEventListener('cancel', sync)
    if (!dialog.open) dialog.showModal()
    return () => {
      // Detach first so tearing down (including StrictMode's double effect) never closes React state.
      dialog.removeEventListener('close', sync)
      dialog.removeEventListener('cancel', sync)
      if (dialog.open) dialog.close()
      if (opener?.isConnected) opener.focus()
    }
  }, [])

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
    <dialog
      ref={ref}
      className="lightbox"
      aria-label={photo.name}
      aria-modal="true"
      onKeyDown={onKeyDown}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose()
      }}
    >
      <div className="lightbox-card">
        <img src={photo.url} alt={photo.name} />
        <div className="lightbox-info">
          <div>
            <h2>{photo.name}</h2>
            <p>{t('viewer.meta', { album: photo.album, date: formatDate(photo.createdAt) })}</p>
          </div>
          <div className="lightbox-actions">
            <button
              aria-label={t('viewer.previous')}
              aria-disabled={!hasPrev}
              onClick={() => hasPrev && onPrev()}
            >
              <Icon name="prev" />
            </button>
            <button
              aria-label={t('viewer.next')}
              aria-disabled={!hasNext}
              onClick={() => hasNext && onNext()}
            >
              <Icon name="next" />
            </button>
            <button aria-pressed={photo.favorite} onClick={() => onFavorite(photo.id)}>
              <Icon name="heart" />
              {t('action.favorite')}
            </button>
            <button onClick={() => onShare(photo)}>
              <Icon name="share" />
              {t('action.share')}
            </button>
            <button onClick={() => onRemove([photo.id])}>
              <Icon name="trash" />
              {t('action.remove')}
            </button>
            <button aria-label={t('viewer.close')} onClick={onClose}>
              <Icon name="close" />
            </button>
          </div>
        </div>
      </div>
    </dialog>
  )
}
