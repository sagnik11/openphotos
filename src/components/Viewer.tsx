import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { formatDate } from '../i18n/format'
import { downloadsOf, type DownloadKind } from '../download'
import { browserCanShow } from '../store/rows'
import type { Photo, ServerMedia } from '../types'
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
  /** Absent for photos the user cannot favorite (someone else's, in an album shared with them). */
  onFavorite?: (id: string) => void
  onShare: (photo: Photo) => void
  /** Server library, the user's own photos: opens the "Edit date" dialog (OP-042). */
  onEditDate?: (photo: Photo) => void
  /** Absent for photos the user cannot remove (someone else's). */
  onRemove?: (ids: string[]) => void
  /** The server library: "Move to Trash" (it asks first) instead of the browser-only library's "Remove". */
  trash?: boolean
  /** Server library: opens the album picker for this photo. */
  onAddToAlbum?: (photo: Photo) => void
  /** Inside an album: makes this photo its cover. */
  onSetCover?: (photo: Photo) => void
  /** The Trash: the viewer is read-only and offers Restore and Delete forever instead of the usual actions. */
  inTrash?: { onRestore: (photo: Photo) => void; onDelete: (photo: Photo) => void }
}

/**
 * A server photo: the preview (a large JPEG the server made), falling back to the original when the browser can
 * show it, then to the thumbnail; the tile's placeholder shows underneath while it loads. Videos play the proxy
 * (or the original when it plays as is) with the poster frame, or say they are still being prepared.
 */
function ServerMediaView({ photo, media }: { photo: Photo; media: ServerMedia }) {
  const { t } = useTranslation()
  const sources = [media.previewUrl, browserCanShow(media.mime) ? media.originalUrl : null, media.thumbUrl].filter(
    (s): s is string => !!s,
  )
  const [failed, setFailed] = useState(0)
  const backdrop = media.placeholder ? { backgroundImage: `url("${media.placeholder}")` } : undefined
  if (media.kind === 'video') {
    if (media.videoStatus === 'ready' && media.videoUrl) {
      return (
        <video
          className="lightbox-media"
          src={media.videoUrl}
          poster={media.posterUrl ?? media.previewUrl ?? undefined}
          controls
          playsInline
          preload="metadata"
          aria-label={photo.name}
        />
      )
    }
    return (
      <div className="lightbox-media lightbox-state" style={backdrop}>
        {media.posterUrl && <img src={media.posterUrl} alt="" />}
        <p role="status">{media.videoStatus === 'failed' ? t('viewer.videoFailed') : t('viewer.videoProcessing')}</p>
      </div>
    )
  }
  const src = sources[failed]
  if (!src) {
    return (
      <div className="lightbox-media lightbox-state" style={backdrop}>
        <p role="status">{media.status === 'pending' ? t('viewer.processing') : t('viewer.noPreview')}</p>
      </div>
    )
  }
  return (
    <div className="lightbox-media" style={backdrop}>
      <img key={src} src={src} alt={photo.name} decoding="async" onError={() => setFailed((n) => n + 1)} />
    </div>
  )
}

/** A download button's name: "Download original", or for a RAW+JPEG pair the type of each file. */
function DownloadLabel({ kind }: { kind: DownloadKind }) {
  const { t } = useTranslation()
  if (kind === 'raw') return t('viewer.downloadRaw')
  if (kind === 'jpeg') return t('viewer.downloadJpeg')
  if (kind === 'heif') return t('viewer.downloadHeif')
  return t('viewer.downloadOriginal')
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
  onEditDate,
  onRemove,
  trash = false,
  onAddToAlbum,
  onSetCover,
  inTrash,
}: Props) {
  const { t } = useTranslation()
  function onKeyDown(e: React.KeyboardEvent) {
    if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return
    // Keys belong to the video controls while they have focus.
    if (e.target instanceof HTMLVideoElement && e.key !== 'Escape') return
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
        {photo.server ? (
          // Keyed by its sources too: a preview made while the viewer is open restarts the fallbacks.
          <ServerMediaView
            key={[photo.id, photo.server.previewUrl, photo.server.originalUrl, photo.server.videoUrl].join(' ')}
            photo={photo}
            media={photo.server}
          />
        ) : (
          <img src={photo.url} alt={photo.name} />
        )}
        <div className="lightbox-info">
          <div>
            <h2>{photo.name}</h2>
            {photo.server ? (
              <p>
                {formatDate(photo.createdAt, photo.server.takenAt.local ? { dateStyle: 'medium', timeStyle: 'short' } : undefined)}
                {photo.server.takenAt.source === 'user' && ` · ${t('viewer.dateEdited')}`}
                {photo.server.ownerName && ` · ${t('viewer.addedBy', { name: photo.server.ownerName })}`}
                {photo.server.trash && ` · ${t('trash.daysLeft', { count: photo.server.trash.daysRemaining })}`}
              </p>
            ) : (
              <p>{t('viewer.meta', { album: photo.album, date: formatDate(photo.createdAt) })}</p>
            )}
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
            {inTrash ? (
              <>
                <Button onClick={() => inTrash.onRestore(photo)}>
                  <Icon name="retry" />
                  {t('trash.restore')}
                </Button>
                <Button onClick={() => inTrash.onDelete(photo)}>
                  <Icon name="trash" />
                  {t('trash.deleteForever')}
                </Button>
              </>
            ) : (
              <>
                {onFavorite && (
                  <Button aria-pressed={photo.favorite} onClick={() => onFavorite(photo.id)}>
                    <Icon name="heart" />
                    {t('action.favorite')}
                  </Button>
                )}
                {/* Links, not buttons: the server sends the file as an attachment (Content-Disposition). */}
                {photo.server &&
                  downloadsOf(photo.server).map((d) => (
                    <a key={d.url} className="btn btn--secondary" href={d.url} download>
                      <DownloadLabel kind={d.kind} />
                    </a>
                  ))}
                {onEditDate && (
                  <Button onClick={() => onEditDate(photo)}>
                    <Icon name="calendar" />
                    {t('viewer.editDate')}
                  </Button>
                )}
                {onAddToAlbum && (
                  <Button onClick={() => onAddToAlbum(photo)}>
                    <Icon name="album" />
                    {t('selection.addToAlbum')}
                  </Button>
                )}
                {onSetCover && (
                  <Button onClick={() => onSetCover(photo)}>
                    <Icon name="star" />
                    {t('albums.setCover')}
                  </Button>
                )}
                <Button onClick={() => onShare(photo)}>
                  <Icon name="share" />
                  {t('action.share')}
                </Button>
                {onRemove && (
                  <Button onClick={() => onRemove([photo.id])}>
                    <Icon name="trash" />
                    {trash ? t('trash.move') : t('action.remove')}
                  </Button>
                )}
              </>
            )}
            <Button iconOnly aria-label={t('viewer.close')} onClick={onClose}>
              <Icon name="close" />
            </Button>
          </div>
        </div>
      </div>
    </Dialog>
  )
}
