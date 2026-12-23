import { useState, type Ref, type SyntheticEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { isApiError } from '../api/http'
import { checkFile } from '../download/foreign'
import type { Photo, ServerMedia } from '../types'
import { StageNote } from './StageNote'
import { videoKey } from './videoKeys'

/**
 * A server video (OP-039): the native player with its controls, the proxy (or the original when it plays as is) and
 * the poster. Never autoplays. While the proxy is being made, or when it failed, the poster and a message instead. A
 * format the server has no decoder for (cinema RAW) does not play in a browser either: the message says so at once.
 * Another person's video that plays as the original may be refused (its location cannot be removed, OP-063): the
 * player cannot say so, so the server is asked and the message shown.
 */
export function VideoView({ photo, media, videoRef }: { photo: Photo; media: ServerMedia; videoRef: Ref<HTMLVideoElement> }) {
  const { t } = useTranslation()
  const [refused, setRefused] = useState<string | null>(null)
  const [broken, setBroken] = useState<HTMLVideoElement | null>(null)
  const url = media.videoUrl
  // The original itself is played: the server could not, or did not have to, make a version for browsers.
  const unconverted = url !== null && url.split('?')[1] === media.originalUrl.split('?')[1]
  const backdrop = media.placeholder ? { backgroundImage: `url("${media.placeholder}")` } : undefined
  if (media.status === 'unsupported' && media.error === 'format') {
    return (
      <div className="lightbox-media lightbox-state">
        <p className="lightbox-message" role="status">
          {t('viewer.noPreview')}
        </p>
      </div>
    )
  }
  if (media.videoStatus === 'ready' && url && refused !== url) {
    return (
      <div className="lightbox-media lightbox-video">
        <video
          ref={videoRef}
          src={url}
          poster={media.posterUrl ?? media.previewUrl ?? undefined}
          controls
          playsInline
          preload="metadata"
          tabIndex={0}
          aria-label={photo.name}
          aria-keyshortcuts="Space K M ArrowLeft ArrowRight"
          onLoadedMetadata={() => setBroken(null)}
          onError={(e: SyntheticEvent<HTMLVideoElement>) => {
            setBroken(e.currentTarget)
            if (media.ownerName === null) return
            checkFile(url).catch((error: unknown) => {
              if (isApiError(error) && error.code === 'location_not_removable') setRefused(url)
            })
          }}
          onKeyDown={(e) => {
            if (videoKey(e.currentTarget, e)) {
              e.preventDefault()
              e.stopPropagation()
            }
          }}
        />
        {broken && (
          <StageNote
            text={unconverted ? t('viewer.videoOriginalFailed') : t('viewer.videoLoadFailed')}
            onRetry={() => {
              setBroken(null)
              broken.load()
            }}
          />
        )}
      </div>
    )
  }
  return (
    <div className="lightbox-media lightbox-state" style={backdrop}>
      {media.posterUrl && <img src={media.posterUrl} alt="" />}
      <p className="lightbox-message" role="status">
        {media.videoStatus !== 'failed' && refused !== url && <span className="spinner" aria-hidden="true" />}
        {url && refused === url ? t('viewer.videoLocation') : media.videoStatus === 'failed' ? t('viewer.videoFailed') : t('viewer.videoProcessing')}
      </p>
    </div>
  )
}
